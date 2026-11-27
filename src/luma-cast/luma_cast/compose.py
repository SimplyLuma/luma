# SPDX-License-Identifier: MPL-2.0
"""Presenting one app: geometry, Luma's window elevation, wallpaper, overlays.

The window layer is drawn on the GPU by one fragment shader (WINDOW_SHADER):
it crops the captured buffer to the visible window (dropping any client-side
shadow margin), scales it into the fitted rectangle, clips it to Luma's window
corner radius, adds the 1 px inner stroke, and draws the three-layer Luma
window shadow analytically, so resizing or following a dialog costs nothing on
the CPU. Tokens come from config/shared/design-tokens.json ("window_elevation",
"radius.window"), copied below and checked by tests/luma-cast/test_compose.py.

The rounded-box shadow is the exact 2D Gaussian convolution of a rounded
rectangle, closed form along x (erf) and numerically integrated along y. The
technique follows Evan Wallace, "Fast Rounded Rectangle Shadows" (2015); the
code here is an independent implementation.
"""
from __future__ import annotations

import math
import os
import time
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

PADDING_FRACTION = 0.04
MAX_UPSCALE = 1.5
WINDOW_RADIUS = 15  # design-tokens.json radius.window, logical px

# design-tokens.json window_elevation: (y offset, blur, spread, alpha) per layer, colour.
ELEVATION = {
    "light": {"color": (25 / 255, 27 / 255, 31 / 255),
              "layers": [(2, 5, 0, 0.18), (18, 42, -14, 0.42), (54, 110, -28, 0.56)],
              "stroke": 0.82},
    "dark": {"color": (9 / 255, 11 / 255, 14 / 255),
             "layers": [(3, 8, 0, 0.38), (22, 52, -15, 0.72), (64, 120, -30, 0.82)],
             "stroke": 0.045},
}


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    w: float
    h: float


def fit_window(content_w: int, content_h: int, out_w: int, out_h: int,
               padding_fraction: float = PADDING_FRACTION, max_upscale: float = MAX_UPSCALE) -> tuple[Rect, float]:
    """Where the window goes on the receiver: centred, ~4% margin, never over-enlarged.

    Returns (rect in output pixels, scale from buffer pixels to output pixels).
    The margin is the same number of pixels on every side (4% of the shorter
    output dimension), so it reads as even.
    """
    if content_w <= 0 or content_h <= 0:
        return Rect(0, 0, 0, 0), 0.0
    margin = round(min(out_w, out_h) * padding_fraction)
    avail_w, avail_h = max(1, out_w - 2 * margin), max(1, out_h - 2 * margin)
    scale = min(avail_w / content_w, avail_h / content_h, max_upscale)
    w, h = round(content_w * scale), round(content_h * scale)
    return Rect(round((out_w - w) / 2), round((out_h - h) / 2), w, h), scale


def dialog_rect(parent: Rect, parent_scale: float, dialog_w: int, dialog_h: int, out_w: int, out_h: int) -> Rect:
    """A dialog over its parent at the parent's scale, like an attached modal dialog."""
    scale = parent_scale
    w, h = dialog_w * scale, dialog_h * scale
    limit_w, limit_h = out_w * 0.96, out_h * 0.96
    if w > limit_w or h > limit_h:
        shrink = min(limit_w / w, limit_h / h)
        w, h = w * shrink, h * shrink
    x = parent.x + (parent.w - w) / 2
    y = parent.y + min(max((parent.h - h) / 2, 0), parent.h * 0.12 + 0) if h < parent.h else parent.y + (parent.h - h) / 2
    x = min(max(x, out_w * 0.02), out_w * 0.98 - w)
    y = min(max(y, out_h * 0.02), out_h * 0.98 - h)
    return Rect(round(x), round(y), round(w), round(h))


def content_bounds(rgba: bytes, width: int, height: int, stride: int | None = None) -> tuple[int, int, int, int] | None:
    """The opaque window inside a captured buffer, dropping client-side shadows and padding.

    Mutter's window streams can be larger than the window (the rest is fully
    transparent), and client-side decorated windows (GTK, libadwaita) draw their
    own shadow into a transparent margin. Rows of the visible window are opaque
    across the window's width except at its rounded corners; shadow pixels never
    are. Returns (x, y, w, h), or None when no opaque window is found (fully
    translucent content), in which case the whole buffer is used.
    """
    stride = stride or width * 4
    if width < 4 or height < 4:
        return None
    opaque = b"\xff"
    rows = [rgba[r * stride + 3:r * stride + width * 4:4] for r in range(height)]
    counts = [row.count(opaque) for row in rows]
    peak = max(counts)
    if peak < 8:
        return None
    # Horizontal extent from the widest rows.
    lefts, rights = [], []
    for row, count in zip(rows, counts):
        if count >= 0.8 * peak:
            first = row.find(opaque * 2)
            if first >= 0:
                lefts.append(first)
                rights.append(row.rfind(opaque * 2) + 2)
    if not lefts:
        return None
    lefts.sort()
    rights.sort()
    left, right = lefts[len(lefts) // 2], rights[len(rights) // 2]
    span = right - left
    if span < 8:
        return None
    dense = [i for i, row in enumerate(rows) if row[left:right].count(opaque) >= 0.6 * span]
    if not dense:
        return None
    top, bottom = dense[0], dense[-1]
    # Rows at the rounded corners are narrower; keep rows opaque across the middle half.
    middle = slice(left + span // 4, right - span // 4)
    width_middle = len(rows[0][middle])
    while top > 0 and rows[top - 1][middle].count(opaque) == width_middle:
        top -= 1
    while bottom < height - 1 and rows[bottom + 1][middle].count(opaque) == width_middle:
        bottom += 1
    return (left, top, span, bottom - top + 1)


# -- the window shader ---------------------------------------------------------------------

WINDOW_SHADER = """
#ifdef GL_ES
precision highp float;
#endif
varying vec2 v_texcoord;
uniform sampler2D tex;

uniform float out_w;
uniform float out_h;
uniform float rect_x;
uniform float rect_y;
uniform float rect_w;
uniform float rect_h;
uniform float crop_x;
uniform float crop_y;
uniform float crop_w;
uniform float crop_h;
uniform float tex_w;
uniform float tex_h;
uniform float radius;
uniform float unit;
uniform float stroke_alpha;
uniform float content_alpha;
uniform float shadow_r;
uniform float shadow_g;
uniform float shadow_b;
uniform float l0_y;
uniform float l0_blur;
uniform float l0_spread;
uniform float l0_alpha;
uniform float l1_y;
uniform float l1_blur;
uniform float l1_spread;
uniform float l1_alpha;
uniform float l2_y;
uniform float l2_blur;
uniform float l2_spread;
uniform float l2_alpha;

float rounded_box_distance(vec2 p, vec2 center, vec2 half_size, float r) {
    vec2 q = abs(p - center) - (half_size - vec2(r));
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r;
}

vec2 erf2(vec2 x) {
    vec2 s = sign(x);
    vec2 a = abs(x);
    vec2 t = 1.0 + (0.278393 + (0.230389 + 0.078108 * (a * a)) * a) * a;
    t = t * t;
    return s - s / (t * t);
}

float gaussian(float x, float sigma) {
    return exp(-(x * x) / (2.0 * sigma * sigma)) / (2.5066282746 * sigma);
}

/* Coverage of a Gaussian-blurred rounded rectangle at p (0..1). */
float rounded_box_shadow(vec2 p, vec2 center, vec2 half_size, float r, float sigma) {
    vec2 q = p - center;
    r = min(r, min(half_size.x, half_size.y));
    float low = q.y - half_size.y;
    float high = q.y + half_size.y;
    float start = clamp(-3.0 * sigma, low, high);
    float end = clamp(3.0 * sigma, low, high);
    float step_size = (end - start) / 6.0;
    float y = start + step_size * 0.5;
    float value = 0.0;
    for (int i = 0; i < 6; i++) {
        float row = q.y - y;
        float d = min(half_size.y - r - abs(row), 0.0);
        float half_w = half_size.x - r + sqrt(max(0.0, r * r - d * d));
        vec2 edges = erf2((vec2(q.x) + vec2(half_w, -half_w)) * (0.7071067812 / sigma));
        value += 0.5 * (edges.x - edges.y) * gaussian(y, sigma) * step_size;
        y += step_size;
    }
    return value;
}

float layer(vec2 p, vec2 center, vec2 half_size, float r, float dy, float blur, float spread, float a) {
    if (a <= 0.0)
        return 0.0;
    vec2 hs = max(half_size + vec2(spread), vec2(1.0));
    float sigma = max(blur * 0.5, 0.5);
    vec2 c = center + vec2(0.0, dy);
    /* Skip pixels the blurred shape cannot reach. */
    if (rounded_box_distance(p, c, hs, max(r + spread, 0.0)) > 3.0 * sigma)
        return 0.0;
    return a * rounded_box_shadow(p, c, hs, max(r + spread, 0.0), sigma);
}

vec4 sample_window(vec2 p) {
    vec2 uv = (p - vec2(rect_x, rect_y)) / vec2(rect_w, rect_h);
    vec2 tuv = vec2(crop_x, crop_y) + uv * vec2(crop_w, crop_h);
    /* Footprint of one output pixel in texels; average 4 taps when shrinking. */
    vec2 footprint = vec2(crop_w * tex_w / rect_w, crop_h * tex_h / rect_h);
    if (footprint.x > 1.4 || footprint.y > 1.4) {
        vec2 o = (footprint * 0.25) / vec2(tex_w, tex_h);
        return 0.25 * (texture2D(tex, tuv + vec2(-o.x, -o.y)) + texture2D(tex, tuv + vec2(o.x, -o.y)) +
                       texture2D(tex, tuv + vec2(-o.x, o.y)) + texture2D(tex, tuv + vec2(o.x, o.y)));
    }
    return texture2D(tex, tuv);
}

void main() {
    vec2 p = v_texcoord * vec2(out_w, out_h);
    vec2 half_size = vec2(rect_w, rect_h) * 0.5;
    vec2 center = vec2(rect_x, rect_y) + half_size;
    float d = rounded_box_distance(p, center, half_size, radius);
    float coverage = clamp(0.5 - d, 0.0, 1.0) * content_alpha;

    float shadow = 0.0;
    if (coverage < 1.0) {
        float s0 = layer(p, center, half_size, radius, l0_y * unit, l0_blur * unit, l0_spread * unit, l0_alpha);
        float s1 = layer(p, center, half_size, radius, l1_y * unit, l1_blur * unit, l1_spread * unit, l1_alpha);
        float s2 = layer(p, center, half_size, radius, l2_y * unit, l2_blur * unit, l2_spread * unit, l2_alpha);
        shadow = (1.0 - (1.0 - s0) * (1.0 - s1) * (1.0 - s2)) * content_alpha;
    }

    vec3 color = vec3(0.0);
    if (coverage > 0.0) {
        vec4 c = sample_window(p);
        color = c.rgb;
        float inner = clamp(0.5 - (d + unit), 0.0, 1.0);
        float stroke = clamp(coverage - inner, 0.0, 1.0) * stroke_alpha;
        color = mix(color, vec3(1.0), stroke);
    }
    float alpha = coverage + shadow * (1.0 - coverage);
    vec3 shadow_color = vec3(shadow_r, shadow_g, shadow_b);
    vec3 straight = alpha > 0.0 ? (color * coverage + shadow_color * shadow * (1.0 - coverage)) / alpha : vec3(0.0);
    gl_FragColor = vec4(straight, alpha);
}
"""


def shader_uniforms(out_w: int, out_h: int, rect: Rect, crop: tuple[float, float, float, float],
                    tex_w: int, tex_h: int, window_scale: float, monitor_scale: float,
                    scheme: str, content_alpha: float = 1.0) -> str:
    """A GstStructure string for glshader's `uniforms` property."""
    tokens = ELEVATION["dark" if scheme == "dark" else "light"]
    unit = max(window_scale * monitor_scale, 0.35)  # output px per logical window px
    radius = WINDOW_RADIUS * unit + 0.5
    fields = {
        "out_w": out_w, "out_h": out_h, "rect_x": rect.x, "rect_y": rect.y, "rect_w": rect.w, "rect_h": rect.h,
        "crop_x": crop[0], "crop_y": crop[1], "crop_w": crop[2], "crop_h": crop[3],
        "tex_w": tex_w, "tex_h": tex_h, "radius": radius, "unit": unit,
        "stroke_alpha": tokens["stroke"], "content_alpha": content_alpha,
        "shadow_r": tokens["color"][0], "shadow_g": tokens["color"][1], "shadow_b": tokens["color"][2],
    }
    for index, (dy, blur, spread, alpha) in enumerate(tokens["layers"]):
        fields[f"l{index}_y"] = dy
        fields[f"l{index}_blur"] = blur
        fields[f"l{index}_spread"] = spread
        fields[f"l{index}_alpha"] = alpha
    return "uniforms, " + ", ".join(f"{k}=(float){float(v):.6f}" for k, v in fields.items())


# -- wallpaper -----------------------------------------------------------------------------------

def color_scheme() -> str:
    try:
        from gi.repository import Gio
        settings = Gio.Settings.new("org.gnome.desktop.interface")
        return "dark" if settings.get_string("color-scheme") == "prefer-dark" else "light"
    except Exception:
        return "light"


def _uri_to_path(uri: str) -> str | None:
    if not uri:
        return None
    if uri.startswith("/"):
        return uri
    parsed = urlparse(uri)
    if parsed.scheme == "file":
        return unquote(parsed.path)
    return None


def resolve_slideshow(path: str, now: float | None = None) -> str | None:
    """The current image of a GNOME time-of-day/slideshow background XML."""
    try:
        root = ElementTree.parse(path).getroot()
    except (OSError, ElementTree.ParseError):
        return None
    start = root.find("starttime")
    if start is not None:
        def num(tag, default=0):
            node = start.find(tag)
            return int(node.text) if node is not None and node.text else default
        begin = time.mktime((num("year", 2011), num("month", 1), num("day", 1),
                             num("hour"), num("minute"), num("second"), 0, 0, -1))
    else:
        begin = 0.0
    items = []
    for element in root:
        if element.tag == "static":
            duration = float(element.findtext("duration", "0"))
            file_ = element.findtext("file")
            items.append((duration, file_, file_))
        elif element.tag == "transition":
            duration = float(element.findtext("duration", "0"))
            items.append((duration, element.findtext("from"), element.findtext("to")))
    total = sum(d for d, _f, _t in items)
    if not items or total <= 0:
        return next((f for _d, f, _t in items if f), None)
    now = time.time() if now is None else now
    offset = (now - begin) % total
    for duration, from_file, to_file in items:
        if offset < duration:
            if from_file != to_file and offset > duration / 2:
                return to_file.strip() if to_file else None
            return from_file.strip() if from_file else None
        offset -= duration
    return items[-1][1]


def wallpaper_path(scheme: str | None = None) -> tuple[str | None, tuple[float, float, float]]:
    """(image path or None, primary colour) for the person's current background."""
    scheme = scheme or color_scheme()
    color = (0.16, 0.18, 0.21)
    try:
        from gi.repository import Gio
        settings = Gio.Settings.new("org.gnome.desktop.background")
        key = "picture-uri-dark" if scheme == "dark" else "picture-uri"
        uri = settings.get_string(key) or settings.get_string("picture-uri")
        options = settings.get_string("picture-options")
        primary = settings.get_string("primary-color")
        if primary.startswith("#") and len(primary) == 7:
            color = tuple(int(primary[i:i + 2], 16) / 255 for i in (1, 3, 5))
        if options == "none":
            return None, color
    except Exception:
        uri = ""
    path = _uri_to_path(uri)
    if path and path.endswith(".xml"):
        path = resolve_slideshow(path)
    if path and os.path.exists(path):
        return path, color
    for fallback in ("/usr/share/backgrounds/luma/prism.png", "/usr/share/backgrounds/default.png"):
        if os.path.exists(fallback):
            return fallback, color
    return None, color


def render_background(out_w: int, out_h: int, scheme: str | None = None, blur: bool = True):
    """The wallpaper covering the output, slightly softened, as an RGBA byte string."""
    import cairo
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
    scheme = scheme or color_scheme()
    path, color = wallpaper_path(scheme)
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, out_w, out_h)
    cr = cairo.Context(surface)
    cr.set_source_rgb(*color)
    cr.paint()
    if path:
        try:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file(path)
            scale = max(out_w / pixbuf.get_width(), out_h / pixbuf.get_height())
            if blur and scale < 4:
                # Soften by shrinking to about 1/6 and growing back in two steps.
                small_w = max(8, round(pixbuf.get_width() * scale / 6))
                small_h = max(8, round(pixbuf.get_height() * scale / 6))
                pixbuf = pixbuf.scale_simple(small_w * 2, small_h * 2, GdkPixbuf.InterpType.HYPER)
                pixbuf = pixbuf.scale_simple(small_w, small_h, GdkPixbuf.InterpType.HYPER)
                pixbuf = pixbuf.scale_simple(small_w * 3, small_h * 3, GdkPixbuf.InterpType.BILINEAR)
            width = round(pixbuf.get_width() * max(out_w / pixbuf.get_width(), out_h / pixbuf.get_height()))
            height = round(pixbuf.get_height() * max(out_w / pixbuf.get_width(), out_h / pixbuf.get_height()))
            pixbuf = pixbuf.scale_simple(max(out_w, width), max(out_h, height), GdkPixbuf.InterpType.BILINEAR)
            _paint_pixbuf(cr, pixbuf, (out_w - pixbuf.get_width()) / 2, (out_h - pixbuf.get_height()) / 2)
        except Exception:
            pass
    surface.flush()
    return surface


def _paint_pixbuf(cr, pixbuf, x: float, y: float) -> None:
    """Paint a GdkPixbuf with cairo without needing Gdk (RGBA -> premultiplied BGRA)."""
    import array
    import cairo
    width, height = pixbuf.get_width(), pixbuf.get_height()
    rowstride, channels = pixbuf.get_rowstride(), pixbuf.get_n_channels()
    pixels = pixbuf.get_pixels()
    stride = cairo.ImageSurface.format_stride_for_width(cairo.FORMAT_ARGB32, width)
    out = bytearray(stride * height)
    for row in range(height):
        src = pixels[row * rowstride: row * rowstride + width * channels]
        if channels == 4:
            r, g, b, a = src[0::4], src[1::4], src[2::4], src[3::4]
            # premultiply only when needed (most wallpapers are opaque)
            if a.count(b"\xff") != width:
                ra, ga, ba = array.array("B", r), array.array("B", g), array.array("B", b)
                for i, alpha in enumerate(a):
                    ra[i] = ra[i] * alpha // 255
                    ga[i] = ga[i] * alpha // 255
                    ba[i] = ba[i] * alpha // 255
                r, g, b = ra.tobytes(), ga.tobytes(), ba.tobytes()
        else:
            r, g, b = src[0::3], src[1::3], src[2::3]
            a = b"\xff" * width
        line = bytearray(width * 4)
        line[0::4], line[1::4], line[2::4], line[3::4] = b, g, r, a
        out[row * stride: row * stride + width * 4] = line
    image = cairo.ImageSurface.create_for_data(out, cairo.FORMAT_ARGB32, width, height, stride)
    cr.set_source_surface(image, x, y)
    cr.paint()


def surface_to_rgba(surface) -> bytes:
    """cairo ARGB32 (premultiplied BGRA, native endian) to straight RGBA bytes."""
    import array
    import sys
    width, height, stride = surface.get_width(), surface.get_height(), surface.get_stride()
    data = bytes(surface.get_data())
    out = bytearray(width * height * 4)
    for row in range(height):
        line = data[row * stride: row * stride + width * 4]
        if sys.byteorder == "little":
            b, g, r, a = line[0::4], line[1::4], line[2::4], line[3::4]
        else:
            a, r, g, b = line[0::4], line[1::4], line[2::4], line[3::4]
        if a.count(b"\xff") != width:
            ra, ga, ba = array.array("B", r), array.array("B", g), array.array("B", b)
            for i, alpha in enumerate(a):
                if 0 < alpha < 255:
                    ra[i] = min(255, ra[i] * 255 // alpha)
                    ga[i] = min(255, ga[i] * 255 // alpha)
                    ba[i] = min(255, ba[i] * 255 // alpha)
            r, g, b = ra.tobytes(), ga.tobytes(), ba.tobytes()
        base = row * width * 4
        out[base:base + width * 4:4] = r
        out[base + 1:base + width * 4:4] = g
        out[base + 2:base + width * 4:4] = b
        out[base + 3:base + width * 4:4] = a
    return bytes(out)


def _draw_text(cr, text: str, x_center: float, y: float, size_px: float, weight: int, rgba) -> float:
    import gi
    gi.require_version("Pango", "1.0")
    gi.require_version("PangoCairo", "1.0")
    from gi.repository import Pango, PangoCairo
    layout = PangoCairo.create_layout(cr)
    description = Pango.FontDescription.from_string("Figtree, Noto Sans, sans-serif")
    description.set_absolute_size(size_px * Pango.SCALE)
    # Pango's enum only names hundreds; the token weights (650) round to the nearest named one.
    description.set_weight(Pango.Weight(min((100, 200, 300, 400, 500, 600, 700, 800, 900),
                                            key=lambda named: abs(named - weight))))
    layout.set_font_description(description)
    layout.set_text(text, -1)
    _ink, logical = layout.get_pixel_extents()
    cr.move_to(x_center - logical.width / 2, y)
    cr.set_source_rgba(*rgba)
    PangoCairo.show_layout(cr, layout)
    return logical.height


def _dim(cr, w: int, h: int, amount: float) -> None:
    cr.set_source_rgba(0, 0, 0, amount)
    cr.rectangle(0, 0, w, h)
    cr.fill()


def _rounded_rect(cr, x, y, w, h, r):
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def render_curtain(out_w: int, out_h: int, text: str = "Paused for privacy", scheme: str | None = None) -> bytes:
    """Wallpaper, a lock glyph and one line of text: shown while a password dialog is open."""
    import cairo
    surface = render_background(out_w, out_h, scheme)
    cr = cairo.Context(surface)
    _dim(cr, out_w, out_h, 0.28)
    unit = out_h / 1080
    disc = 132 * unit
    cx, cy = out_w / 2, out_h / 2 - 40 * unit
    cr.arc(cx, cy, disc / 2, 0, 2 * math.pi)
    cr.set_source_rgba(1, 1, 1, 0.16)
    cr.fill()
    # padlock: shackle and body
    body_w, body_h = 46 * unit, 36 * unit
    cr.set_line_width(7 * unit)
    cr.set_source_rgba(1, 1, 1, 0.96)
    cr.arc(cx, cy - body_h * 0.18, 15 * unit, math.pi, 2 * math.pi)
    cr.line_to(cx + 15 * unit, cy - body_h * 0.02)
    cr.move_to(cx - 15 * unit, cy - body_h * 0.18)
    cr.line_to(cx - 15 * unit, cy - body_h * 0.02)
    cr.stroke()
    _rounded_rect(cr, cx - body_w / 2, cy - body_h * 0.05, body_w, body_h, 6 * unit)
    cr.fill()
    _draw_text(cr, text, cx, cy + disc / 2 + 28 * unit, 40 * unit, 600, (1, 1, 1, 0.96))
    surface.flush()
    return surface_to_rgba(surface)


def app_icon_pixbuf(app_id: str, size: int):
    import gi
    gi.require_version("Gio", "2.0")
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf, Gio
    if not app_id:
        return None
    try:
        info = Gio.DesktopAppInfo.new(app_id if app_id.endswith(".desktop") else app_id + ".desktop")
    except TypeError:  # no such desktop file
        info = None
    icon = info.get_icon() if info else None
    names = []
    if isinstance(icon, Gio.ThemedIcon):
        names = list(icon.get_names())
    elif isinstance(icon, Gio.FileIcon):
        path = icon.get_file().get_path()
        if path:
            try:
                return GdkPixbuf.Pixbuf.new_from_file_at_size(path, size, size)
            except Exception:
                return None
    data_dirs = [os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share"))]
    data_dirs += os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":")
    for name in names:
        for base in data_dirs:
            for theme in ("Prairie", "hicolor"):
                for sub in ("scalable/apps", "512x512/apps", "256x256/apps", "128x128/apps"):
                    for ext in (".svg", ".png"):
                        path = os.path.join(base, "icons", theme, sub, name + ext)
                        if os.path.exists(path):
                            try:
                                return GdkPixbuf.Pixbuf.new_from_file_at_size(path, size, size)
                            except Exception:
                                continue
    return None


def app_name(app_id: str) -> str:
    try:
        from gi.repository import Gio
        try:
            info = Gio.DesktopAppInfo.new(app_id if app_id.endswith(".desktop") else app_id + ".desktop")
        except TypeError:
            info = None
        if info:
            return info.get_display_name() or info.get_name()
    except Exception:
        pass
    return ""


def render_placeholder(out_w: int, out_h: int, app_id: str, title: str, subtitle: str,
                       scheme: str | None = None) -> bytes:
    """Shown while the shared app is minimized: its icon and name on the wallpaper."""
    import cairo
    surface = render_background(out_w, out_h, scheme)
    cr = cairo.Context(surface)
    _dim(cr, out_w, out_h, 0.18)
    unit = out_h / 1080
    size = round(128 * unit)
    cx, cy = out_w / 2, out_h / 2 - 60 * unit
    pixbuf = app_icon_pixbuf(app_id, size)
    if pixbuf is not None:
        _paint_pixbuf(cr, pixbuf, cx - pixbuf.get_width() / 2, cy - pixbuf.get_height() / 2)
    else:
        _rounded_rect(cr, cx - size / 2, cy - size / 2, size, size, size * 0.25)
        cr.set_source_rgba(1, 1, 1, 0.22)
        cr.fill()
    y = cy + size / 2 + 30 * unit
    y += _draw_text(cr, title, cx, y, 40 * unit, 650, (1, 1, 1, 0.97)) + 8 * unit
    _draw_text(cr, subtitle, cx, y, 26 * unit, 500, (1, 1, 1, 0.78))
    surface.flush()
    return surface_to_rgba(surface)
