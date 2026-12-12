# SPDX-License-Identifier: Apache-2.0
"""PDF pages for Notes: each page drawn once (Poppler) as a picture to write on.

A page becomes an ordinary picture run, so every device and older Notes show it, and ink goes on top of
it like on any picture (GoodNotes, Notability and Xournal++ all treat an imported page as the page you
write on). Pages are drawn at twice their size in points: sharp at 200 % on a 1x screen.
"""

from __future__ import annotations

import io

MAX_PDF_BYTES = 200 * 1024 * 1024
MAX_PAGES = 200
PAGE_SCALE = 2.0


def is_pdf(data: bytes) -> bool:
    return data[:1024].lstrip().startswith(b"%PDF-")


def pdf_document(data: bytes):
    """The Poppler document, or None when the bytes are not a PDF Notes can open (or are locked)."""
    import gi
    gi.require_version("Poppler", "0.18")
    from gi.repository import GLib, Poppler
    try:
        return Poppler.Document.new_from_bytes(GLib.Bytes.new(data), None)
    except GLib.Error:
        return None


def page_png(document, index: int, scale: float = PAGE_SCALE) -> tuple[bytes, float, float]:
    """Page `index` drawn on white: (PNG bytes, width in points, height in points)."""
    import cairo
    page = document.get_page(index)
    width, height = page.get_size()
    surface = cairo.ImageSurface(cairo.FORMAT_RGB24, max(1, int(round(width * scale))),
                                 max(1, int(round(height * scale))))
    context = cairo.Context(surface)
    context.set_source_rgb(1, 1, 1)
    context.paint()
    context.scale(scale, scale)
    page.render_for_printing(context)
    out = io.BytesIO()
    surface.write_to_png(out)
    return out.getvalue(), float(width), float(height)
