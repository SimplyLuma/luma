# SPDX-License-Identifier: Apache-2.0
"""Photos of people at the size a list shows them.

An address book keeps a photo as it came, often 700 pixels wide and more. A
row shows 26. Opening one takes 5 ms and keeps 2 MB, so a list of hundreds
held up its window for seconds. `avatar` answers at once; its photo appears
when a thread has made it small, and is kept, so a list that is made again (a
search) has it from the start.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import weakref

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GLib, GObject, Gtk  # noqa: E402

from luma_appkit import PersonAvatar  # noqa: E402

SIDE = 96        # pixels: a row's face at three times its size
KEPT = 2000      # 36 KB each

_pictures: dict[bytes, "LatePicture"] = {}
_workers = ThreadPoolExecutor(2, thread_name_prefix="face")
# What GdkTexture itself reads (JPEG, PNG, TIFF); anything else stays initials.
_READABLE = (b"\xff\xd8", b"\x89PNG", b"II*\0", b"MM\0*")


class LatePicture(GObject.Object, Gdk.Paintable):
    """A square picture that draws nothing until `fill`."""

    __gtype_name__ = "PrairieLatePicture"

    def __init__(self) -> None:
        super().__init__()
        self.texture: Gdk.Texture | None = None
        self.shown_by: list[weakref.ref[Gtk.Widget]] = []

    def fill(self, texture: Gdk.Texture | None) -> bool:
        self.texture = texture
        for widget in filter(None, (reference() for reference in self.shown_by)):
            widget.queue_draw()
        self.shown_by.clear()
        return GLib.SOURCE_REMOVE

    def do_get_intrinsic_width(self) -> int:
        return SIDE

    def do_get_intrinsic_height(self) -> int:
        return SIDE

    def do_snapshot(self, snapshot: Gdk.Snapshot, width: float, height: float) -> None:
        if self.texture is not None:
            self.texture.snapshot(snapshot, width, height)


def shrink(data: bytes) -> Gdk.Texture | None:
    """The middle of a photo, SIDE pixels square; None when it can't be read. Any thread."""
    try:
        photo = Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
    except GLib.Error:
        return None
    width, height = photo.get_width(), photo.get_height()
    side = min(width, height)
    downloader = Gdk.TextureDownloader.new(photo)
    downloader.set_format(Gdk.MemoryFormat.R8G8B8A8)
    pixels, stride = downloader.download_bytes()
    whole = GdkPixbuf.Pixbuf.new_from_bytes(pixels, GdkPixbuf.Colorspace.RGB, True, 8, width, height, stride)
    small = whole.new_subpixbuf((width - side) // 2, (height - side) // 2, side, side).scale_simple(
        SIDE, SIDE, GdkPixbuf.InterpType.BILINEAR)
    return Gdk.MemoryTexture.new(SIDE, SIDE, Gdk.MemoryFormat.R8G8B8A8, small.read_pixel_bytes(),
                                 small.get_rowstride())


def small(data: bytes | None) -> LatePicture | None:
    """The photo for a list's row; None when there is none a row can show."""
    if not data or not data.startswith(_READABLE):
        return None
    picture = _pictures.get(data)
    if picture is None:
        if len(_pictures) >= KEPT:
            _pictures.clear()
        picture = _pictures[data] = LatePicture()
        _workers.submit(lambda: GLib.idle_add(picture.fill, shrink(data)))
    return picture


def avatar(name: str, size: int, photo: bytes | None, *, hue: float | None = None) -> PersonAvatar:
    """A person's face for a list."""
    picture = small(photo)
    face = PersonAvatar(name, size, picture=picture, hue=hue)
    if picture is not None and picture.texture is None:
        picture.shown_by.append(weakref.ref(face.get_first_child()))
    return face
