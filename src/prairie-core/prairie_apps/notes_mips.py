# SPDX-License-Identifier: Apache-2.0
"""Smaller copies of a note's pictures for drawing them small (mipmaps), made once and kept.

A PDF page is a 1190 x 1684 picture. Drawn smaller than that with the trilinear filter, the Cairo renderer
filters every pixel of it again each frame (about 15 ms a page on the build rig, every frame of a pan, at
any zoom below 200 %), and the GL renderers sample a texture many times the size shown. A picture drawn
at under half its size is drawn from a copy halved as often as it takes to stay at least as large as it
shows, with the linear filter: the cost follows what shows, not the picture. Copies are made in idle time,
one halving per step; until one is ready the picture is drawn as before.
"""

from __future__ import annotations

MIN_SIDE = 16


def choose(picture, shown_px: float, ready=None):
    """(texture, linear): what to draw `picture` from when its whole image is `shown_px` wide on screen.
    `linear` means the texture is within 2x of that size (the linear filter is enough). `ready()` is called
    once a copy that was missing is made."""
    source = picture.texture
    levels = getattr(picture, "_mips", None)
    if levels is None or levels[0] is not source:
        levels = picture._mips = [source]
        picture._mips_queued, picture._mips_want = False, 0
    width, side = source.get_width(), min(source.get_width(), source.get_height())
    want = 0
    while width / 2 ** (want + 1) >= shown_px and side / 2 ** (want + 1) >= MIN_SIDE:
        want += 1
    have = min(want, len(levels) - 1)
    if have < want:
        _queue(picture, want, ready)
    return levels[have], width / (2 ** have) < 2 * shown_px


def _queue(picture, want: int, ready) -> None:
    picture._mips_want = max(want, getattr(picture, "_mips_want", 0))
    if picture._mips_queued:
        return
    picture._mips_queued = True
    from gi.repository import GLib
    source = picture.texture

    def step():
        levels = getattr(picture, "_mips", None)
        if levels is None or levels[0] is not source or picture.texture is not source:
            picture._mips_queued = False
            return False
        if len(levels) - 1 < picture._mips_want:
            levels.append(halve(levels[-1]))
            if len(levels) - 1 < picture._mips_want:
                return True
        picture._mips_queued = False
        if ready is not None:
            ready()
        return False
    GLib.idle_add(step, priority=GLib.PRIORITY_LOW)


def halve(texture):
    """`texture` at half its size (box filtered), as a premultiplied BGRA memory texture."""
    import cairo
    from gi.repository import Gdk, GLib
    w, h = texture.get_width(), texture.get_height()
    down = Gdk.TextureDownloader.new(texture)
    down.set_format(Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED)
    data, stride = down.download_bytes()
    src = cairo.ImageSurface.create_for_data(bytearray(data.get_data()), cairo.FORMAT_ARGB32, w, h, stride)
    nw, nh = max(1, (w + 1) // 2), max(1, (h + 1) // 2)
    dst = cairo.ImageSurface(cairo.FORMAT_ARGB32, nw, nh)
    cr = cairo.Context(dst)
    cr.scale(nw / w, nh / h)
    cr.set_source_surface(src, 0, 0)
    cr.get_source().set_filter(cairo.FILTER_GOOD)
    cr.paint()
    dst.flush()
    return Gdk.MemoryTexture.new(nw, nh, Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED,
                                 GLib.Bytes.new(bytes(dst.get_data())), dst.get_stride())
