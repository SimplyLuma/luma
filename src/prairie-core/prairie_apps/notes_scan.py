# SPDX-License-Identifier: Apache-2.0
"""Document scanning maths for Notes: find a page in a small grey frame, map it flat, clean it up.

The Notes runtime has neither OpenCV nor numpy, so everything here is plain Python on small frames
(about 160 x 120 for detection) and cairo/GdkPixbuf (C) for full-size pixels:

- `find_page`: Otsu split, the largest bright region, its convex hull cut down to four corners.
- `homography`/`project`: the 3 x 3 map between a quad and a rectangle (8 x 8 linear solve).
- `flatten`: the perspective correction at full size, drawn as a fine mesh of affine triangles with
  cairo (bilinear), which is indistinguishable from a true projective warp at 32 x 32 cells.
- `apply_filter`: Colour / Greyscale / B&W / Photo, Apple Notes' four scan filters, built from a
  divide-by-background (cairo colour dodge) and byte lookup tables.

Corners are (x, y) fractions of the frame, in the order top-left, top-right, bottom-right, bottom-left.
"""
from __future__ import annotations

import math
from collections import deque

FILTERS = (("colour", "Colour"), ("grey", "Greyscale"), ("mono", "B&W"), ("photo", "Photo"))
MAX_EDGE = 3000
JPEG_QUALITY = 85

Point = tuple[float, float]


# ---------------------------------------------------------------------------------------------- detection

def otsu(grey: bytes) -> int:
    """The threshold that best splits the values into two classes."""
    histogram = [0] * 256
    for value in grey:
        histogram[value] += 1
    total = len(grey)
    if total == 0:
        return 128
    weighted = sum(i * n for i, n in enumerate(histogram))
    below = below_sum = 0
    best, best_score = 128, -1.0
    for t in range(256):
        below += histogram[t]
        if below == 0:
            continue
        above = total - below
        if above == 0:
            break
        below_sum += t * histogram[t]
        mean_below = below_sum / below
        mean_above = (weighted - below_sum) / above
        score = below * above * (mean_below - mean_above) ** 2
        if score > best_score:
            best, best_score = t, score
    return best


def blur(grey: bytes, width: int, height: int) -> bytes:
    """A 3 x 3 box blur (small frames only): keeps text from splitting the page into islands."""
    out = bytearray(grey)
    for y in range(1, height - 1):
        row = y * width
        for x in range(1, width - 1):
            i = row + x
            out[i] = (grey[i - width - 1] + grey[i - width] + grey[i - width + 1] + grey[i - 1] + grey[i]
                      + grey[i + 1] + grey[i + width - 1] + grey[i + width] + grey[i + width + 1]) // 9
    return bytes(out)


def largest_region(mask: bytearray, width: int, height: int) -> tuple[int, list[tuple[int, int]]]:
    """(pixel count, per-row (first, last) x spans) of the largest 4-connected set region."""
    seen = bytearray(len(mask))
    best_count, best_rows = 0, []
    for start in range(len(mask)):
        if not mask[start] or seen[start]:
            continue
        seen[start] = 1
        queue = deque((start,))
        count = 0
        rows: dict[int, list[int]] = {}
        while queue:
            i = queue.popleft()
            count += 1
            y, x = divmod(i, width)
            span = rows.get(y)
            if span is None:
                rows[y] = [x, x]
            elif x < span[0]:
                span[0] = x
            elif x > span[1]:
                span[1] = x
            for j in (i - width if y else -1, i + width if y < height - 1 else -1,
                      i - 1 if x else -1, i + 1 if x < width - 1 else -1):
                if j >= 0 and mask[j] and not seen[j]:
                    seen[j] = 1
                    queue.append(j)
        if count > best_count:
            best_count, best_rows = count, [(y, s[0], s[1]) for y, s in rows.items()]
    return best_count, best_rows


def convex_hull(points: list[Point]) -> list[Point]:
    """Andrew's monotone chain, counter-clockwise in y-down coordinates reads clockwise on screen."""
    points = sorted(set(points))
    if len(points) <= 2:
        return points

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lower, upper = [], []
    for p in points:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(points):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def area(polygon: list[Point]) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(polygon, polygon[1:] + polygon[:1]))) / 2


def reduce_to_quad(hull: list[Point]) -> list[Point] | None:
    """The largest-area quadrilateral on the hull's corners. The hull is first thinned (least-area
    vertices dropped) to 16 corners, which keeps every real corner of a page."""
    polygon = list(hull)
    if len(polygon) < 4:
        return None
    while len(polygon) > 16:
        n = len(polygon)
        losses = [area([polygon[i - 1], polygon[i], polygon[(i + 1) % n]]) for i in range(n)]
        polygon.pop(losses.index(min(losses)))
    from itertools import combinations
    return list(max(combinations(polygon, 4), key=lambda quad: area(list(quad))))


def _fit_line(points: list[Point]) -> tuple[float, float, float] | None:
    """Total least squares: (a, b, c) with a x + b y = c and a^2 + b^2 = 1."""
    if len(points) < 2:
        return None
    mx = sum(p[0] for p in points) / len(points)
    my = sum(p[1] for p in points) / len(points)
    sxx = sum((p[0] - mx) ** 2 for p in points)
    syy = sum((p[1] - my) ** 2 for p in points)
    sxy = sum((p[0] - mx) * (p[1] - my) for p in points)
    theta = 0.5 * math.atan2(2 * sxy, sxx - syy)          # the line's direction
    a, b = -math.sin(theta), math.cos(theta)
    return a, b, a * mx + b * my


def refine(quad: list[Point], outline: list[Point]) -> list[Point]:
    """Corners where lines fitted to each side's outline points meet (the hull's corners are cut)."""
    lines = []
    for i in range(4):
        p, q = quad[i], quad[(i + 1) % 4]
        length = math.dist(p, q)
        if length < 1e-6:
            return quad
        ux, uy = (q[0] - p[0]) / length, (q[1] - p[1]) / length
        near = [pt for pt in outline
                if abs((pt[0] - p[0]) * uy - (pt[1] - p[1]) * ux) < max(1.5, 0.04 * length)
                and 0.15 * length < (pt[0] - p[0]) * ux + (pt[1] - p[1]) * uy < 0.85 * length]
        line = _fit_line(near)
        if line is None:
            return quad
        lines.append(line)
    corners = []
    for i in range(4):
        a1, b1, c1 = lines[i - 1]
        a2, b2, c2 = lines[i]
        det = a1 * b2 - a2 * b1
        if abs(det) < 1e-6:
            return quad
        corners.append(((c1 * b2 - c2 * b1) / det, (a1 * c2 - a2 * c1) / det))
    return corners


def order_corners(quad: list[Point]) -> list[Point]:
    """Top-left, top-right, bottom-right, bottom-left (clockwise on screen from the top-left)."""
    cx = sum(p[0] for p in quad) / 4
    cy = sum(p[1] for p in quad) / 4
    ring = sorted(quad, key=lambda p: math.atan2(p[1] - cy, p[0] - cx))      # clockwise on screen
    first = min(range(4), key=lambda i: ring[i][0] + ring[i][1])
    return ring[first:] + ring[:first]


def is_convex(quad: list[Point]) -> bool:
    signs = set()
    for i in range(4):
        a, b, c = quad[i], quad[(i + 1) % 4], quad[(i + 2) % 4]
        z = (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
        if abs(z) < 1e-9:
            return False
        signs.add(z > 0)
    return len(signs) == 1


def corner_angles(quad: list[Point]) -> list[float]:
    angles = []
    for i in range(4):
        a, b, c = quad[i - 1], quad[i], quad[(i + 1) % 4]
        u, v = (a[0] - b[0], a[1] - b[1]), (c[0] - b[0], c[1] - b[1])
        norm = math.hypot(*u) * math.hypot(*v)
        angles.append(math.degrees(math.acos(max(-1.0, min(1.0, (u[0] * v[0] + u[1] * v[1]) / norm))))
                      if norm else 0.0)
    return angles


def find_page(grey: bytes, width: int, height: int) -> list[Point] | None:
    """The page's corners in a small grey frame (fractions of the frame), or None when no page shows.

    A page is the largest region brighter than the Otsu split: between 8 % and 92 % of the frame, close
    to its own four-corner outline, with no corner sharper than 40 degrees."""
    if width < 8 or height < 8 or len(grey) < width * height:
        return None
    grey = blur(bytes(grey[:width * height]), width, height)
    threshold = otsu(grey)
    lo, hi = min(grey), max(grey)
    if hi - lo < 40:                       # a flat frame: nothing to tell apart
        return None
    table = bytes(1 if v > threshold else 0 for v in range(256))
    mask = bytearray(grey.translate(table))
    count, rows = largest_region(mask, width, height)
    if not width * height * 0.08 <= count <= width * height * 0.92:
        return None
    columns: dict[int, list[int]] = {}
    for y, x0, x1 in rows:
        for x in range(x0, x1 + 1):
            span = columns.get(x)
            if span is None:
                columns[x] = [y, y]
            elif y < span[0]:
                span[0] = y
            elif y > span[1]:
                span[1] = y
    outline = [(x0 + 0.5, y + 0.5) for y, x0, _x1 in rows] + [(x1 + 0.5, y + 0.5) for y, _x0, x1 in rows]
    outline += [(x + 0.5, y0 + 0.5) for x, (y0, _y1) in columns.items()]
    outline += [(x + 0.5, y1 + 0.5) for x, (_y0, y1) in columns.items()]
    hull = convex_hull(outline)
    quad = reduce_to_quad(hull)
    if quad is None:
        return None
    quad = refine(order_corners(quad), outline)
    if not is_convex(quad) or min(corner_angles(quad)) < 40:
        return None
    if not 0.85 * area(quad) <= count <= 1.1 * area(quad):   # not four-sided (a hand, a blob, a plate)
        return None
    return [(x / width, y / height) for x, y in quad]


def steady(previous: list[Point] | None, current: list[Point] | None, tolerance: float = 0.02) -> bool:
    """Whether two detections are the same page held still (every corner within `tolerance`)."""
    if previous is None or current is None:
        return False
    return max(math.hypot(a[0] - b[0], a[1] - b[1]) for a, b in zip(previous, current)) <= tolerance


# ---------------------------------------------------------------------------------------------- geometry

def solve(matrix: list[list[float]], vector: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting."""
    n = len(vector)
    rows = [row[:] + [value] for row, value in zip(matrix, vector)]
    for column in range(n):
        pivot = max(range(column, n), key=lambda r: abs(rows[r][column]))
        if abs(rows[pivot][column]) < 1e-12:
            raise ValueError("the corners do not make a quadrilateral")
        rows[column], rows[pivot] = rows[pivot], rows[column]
        for r in range(column + 1, n):
            factor = rows[r][column] / rows[column][column]
            for c in range(column, n + 1):
                rows[r][c] -= factor * rows[column][c]
    result = [0.0] * n
    for r in range(n - 1, -1, -1):
        result[r] = (rows[r][n] - sum(rows[r][c] * result[c] for c in range(r + 1, n))) / rows[r][r]
    return result


def homography(source: list[Point], target: list[Point]) -> list[float]:
    """The 3 x 3 projective map (row-major, h33 = 1) that takes each source point to its target."""
    matrix, vector = [], []
    for (x, y), (u, v) in zip(source, target):
        matrix.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        vector.append(u)
        matrix.append([0, 0, 0, x, y, 1, -v * x, -v * y])
        vector.append(v)
    return solve(matrix, vector) + [1.0]


def project(h: list[float], x: float, y: float) -> Point:
    w = h[6] * x + h[7] * y + h[8]
    return (h[0] * x + h[1] * y + h[2]) / w, (h[3] * x + h[4] * y + h[5]) / w


def flat_size(corners: list[Point], max_edge: int = MAX_EDGE) -> tuple[int, int]:
    """The flattened page's size in pixels for corners in pixels: its longer opposite sides, scaled
    down so neither edge passes `max_edge`."""
    tl, tr, br, bl = corners
    width = max(math.dist(tl, tr), math.dist(bl, br))
    height = max(math.dist(tl, bl), math.dist(tr, br))
    scale = min(1.0, max_edge / max(width, height, 1.0))
    return max(1, round(width * scale)), max(1, round(height * scale))


# ---------------------------------------------------------------------------------------------- pixels

def texture_of(pixbuf):
    """A Gdk.Texture of a pixbuf's pixels (Gdk.Texture.new_for_pixbuf is deprecated)."""
    from gi.repository import Gdk
    fmt = Gdk.MemoryFormat.R8G8B8A8 if pixbuf.get_has_alpha() else Gdk.MemoryFormat.R8G8B8
    return Gdk.MemoryTexture.new(pixbuf.get_width(), pixbuf.get_height(), fmt, pixbuf.read_pixel_bytes(),
                                 pixbuf.get_rowstride())


def _surface_from_pixbuf(pixbuf):
    import cairo
    from gi.repository import Gdk
    downloader = Gdk.TextureDownloader.new(texture_of(pixbuf))
    downloader.set_format(Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED)       # cairo's ARGB32, little-endian
    data, stride = downloader.download_bytes()
    surface = cairo.ImageSurface.create_for_data(bytearray(data.get_data()), cairo.FORMAT_ARGB32,
                                                 pixbuf.get_width(), pixbuf.get_height(), stride)
    return surface


def _pixbuf_from_surface(surface):
    from gi.repository import Gdk, GdkPixbuf, GLib
    surface.flush()
    width, height, stride = surface.get_width(), surface.get_height(), surface.get_stride()
    texture = Gdk.MemoryTexture.new(width, height, Gdk.MemoryFormat.B8G8R8X8, GLib.Bytes.new(bytes(surface.get_data())), stride)
    downloader = Gdk.TextureDownloader.new(texture)
    downloader.set_format(Gdk.MemoryFormat.R8G8B8)
    data, rowstride = downloader.download_bytes()
    return GdkPixbuf.Pixbuf.new_from_bytes(data, GdkPixbuf.Colorspace.RGB, False, 8, width, height, rowstride)


def flatten(pixbuf, corners: list[Point], max_edge: int = MAX_EDGE, cells: int = 32):
    """The page inside `corners` (fractions of `pixbuf`) mapped flat to a rectangle, as a new pixbuf."""
    import cairo
    w, h = pixbuf.get_width(), pixbuf.get_height()
    quad = [(x * w, y * h) for x, y in corners]
    out_w, out_h = flat_size(quad, max_edge)
    to_source = homography([(0, 0), (out_w, 0), (out_w, out_h), (0, out_h)], quad)
    pattern = cairo.SurfacePattern(_surface_from_pixbuf(pixbuf))
    pattern.set_filter(cairo.FILTER_BILINEAR)
    pattern.set_extend(cairo.EXTEND_PAD)
    target = cairo.ImageSurface(cairo.FORMAT_RGB24, out_w, out_h)
    cr = cairo.Context(target)
    cr.set_antialias(cairo.ANTIALIAS_NONE)       # cells tile exactly: no hairline seams
    xs = [out_w * i / cells for i in range(cells + 1)]
    ys = [out_h * j / cells for j in range(cells + 1)]
    grid = [[project(to_source, x, y) for x in xs] for y in ys]
    for j in range(cells):
        for i in range(cells):
            d = ((xs[i], ys[j]), (xs[i + 1], ys[j]), (xs[i + 1], ys[j + 1]), (xs[i], ys[j + 1]))
            s = (grid[j][i], grid[j][i + 1], grid[j + 1][i + 1], grid[j + 1][i])
            for a, b, c in ((0, 1, 2), (0, 2, 3)):
                affine = _affine((d[a], d[b], d[c]), (s[a], s[b], s[c]))
                if affine is None:
                    continue
                cr.save()
                cr.move_to(*d[a])
                cr.line_to(*d[b])
                cr.line_to(*d[c])
                cr.close_path()
                cr.clip()
                pattern.set_matrix(cairo.Matrix(*affine))
                cr.set_source(pattern)
                cr.paint()
                cr.restore()
    return _pixbuf_from_surface(target)


def _affine(dest, source):
    """cairo matrix (xx, yx, xy, yy, x0, y0) taking the destination triangle onto the source one."""
    (x0, y0), (x1, y1), (x2, y2) = dest
    det = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
    if abs(det) < 1e-9:
        return None
    (u0, v0), (u1, v1), (u2, v2) = source
    a = ((u1 - u0) * (y2 - y0) - (u2 - u0) * (y1 - y0)) / det
    b = ((u2 - u0) * (x1 - x0) - (u1 - u0) * (x2 - x0)) / det
    c = ((v1 - v0) * (y2 - y0) - (v2 - v0) * (y1 - y0)) / det
    d = ((v2 - v0) * (x1 - x0) - (v1 - v0) * (x2 - x0)) / det
    return a, c, b, d, u0 - a * x0 - b * y0, v0 - c * x0 - d * y0


def _lut(pixbuf, table: bytes):
    from gi.repository import GdkPixbuf, GLib
    data = pixbuf.read_pixel_bytes().get_data().translate(table)
    return GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(data), GdkPixbuf.Colorspace.RGB, pixbuf.get_has_alpha(), 8,
                                           pixbuf.get_width(), pixbuf.get_height(), pixbuf.get_rowstride())


def _levels(black: int, white: int, gamma: float = 1.0) -> bytes:
    out = bytearray(256)
    for v in range(256):
        t = min(1.0, max(0.0, (v - black) / max(1, white - black)))
        out[v] = round(255 * t ** gamma)
    return bytes(out)


def _dilate(surface, radius: int):
    """A max filter (brightest within `radius`, a square), as LIGHTEN paints of shifted copies."""
    import cairo
    w, h = surface.get_width(), surface.get_height()
    for axis in (0, 1):
        out = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
        cr = cairo.Context(out)
        cr.set_source_surface(surface, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_LIGHTEN)
        for step in range(-radius, radius + 1):
            if step:
                pattern = cairo.SurfacePattern(surface)
                pattern.set_extend(cairo.EXTEND_PAD)
                pattern.set_matrix(cairo.Matrix(x0=-step if axis == 0 else 0, y0=-step if axis == 1 else 0))
                cr.set_source(pattern)
                cr.paint()
        surface = out
    return surface


def even_paper(pixbuf):
    """Divide by the page's own lighting, so shadows and tints go white and ink keeps its colour.

    The lighting is the page with the ink taken out: shrunk 8 times, the brightest within 3 (ink is
    thinner than that), then smoothed back up to full size."""
    import cairo
    from gi.repository import GdkPixbuf
    pixbuf = opaque(pixbuf)
    w, h = pixbuf.get_width(), pixbuf.get_height()
    small = pixbuf.scale_simple(max(1, w // 8), max(1, h // 8), GdkPixbuf.InterpType.TILES)
    lit = _pixbuf_from_surface(_dilate(_surface_from_pixbuf(small), 3))
    lit = lit.scale_simple(max(1, w // 32), max(1, h // 32), GdkPixbuf.InterpType.TILES)
    background = lit.scale_simple(w, h, GdkPixbuf.InterpType.BILINEAR)
    inverted = _lut(background, bytes(255 - v for v in range(256)))
    surface = _surface_from_pixbuf(pixbuf)
    cr = cairo.Context(surface)
    cr.set_operator(cairo.OPERATOR_COLOR_DODGE)               # page / (1 - (1 - background))
    cr.set_source_surface(_surface_from_pixbuf(inverted), 0, 0)
    cr.paint()
    return _pixbuf_from_surface(surface)


def apply_filter(pixbuf, kind: str):
    """Apple Notes' scan filters: Colour (clean paper, ink keeps its colour), Greyscale, B&W, Photo."""
    if kind == "photo":
        return pixbuf
    if kind not in ("colour", "grey", "mono"):
        raise ValueError(f"unknown scan filter {kind!r}")
    clean = _lut(even_paper(pixbuf), _levels(60, 240, 1.2))
    if kind == "colour":
        return clean
    grey = clean.copy()
    clean.saturate_and_pixelate(grey, 0.0, False)
    if kind == "grey":
        return grey
    return _lut(grey, bytes(0 if v < 200 else 255 for v in range(256)))


def opaque(pixbuf):
    """The pixbuf on white, without an alpha channel (JPEG and the filters work on RGB)."""
    if not pixbuf.get_has_alpha():
        return pixbuf
    from gi.repository import GdkPixbuf
    flat = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, pixbuf.get_width(), pixbuf.get_height())
    flat.fill(0xffffffff)
    pixbuf.composite(flat, 0, 0, pixbuf.get_width(), pixbuf.get_height(), 0, 0, 1, 1,
                     GdkPixbuf.InterpType.NEAREST, 255)
    return flat


def fit_edge(pixbuf, max_edge: int = MAX_EDGE):
    from gi.repository import GdkPixbuf
    w, h = pixbuf.get_width(), pixbuf.get_height()
    scale = max_edge / max(w, h)
    if scale >= 1:
        return pixbuf
    return pixbuf.scale_simple(max(1, round(w * scale)), max(1, round(h * scale)), GdkPixbuf.InterpType.HYPER)


def jpeg_bytes(pixbuf, quality: int = JPEG_QUALITY, max_edge: int = MAX_EDGE) -> bytes:
    """What Notes stores for a capture: at most `max_edge` on the long side, JPEG at `quality`."""
    pixbuf = opaque(fit_edge(pixbuf, max_edge))
    ok, data = pixbuf.save_to_bufferv("jpeg", ["quality"], [str(quality)])
    if not ok:
        raise OSError("The picture could not be encoded.")
    return bytes(data)


def grey_thumbnail(pixbuf, longest: int = 160) -> tuple[bytes, int, int]:
    """A small grey copy of a pixbuf for `find_page` (bytes, width, height)."""
    from gi.repository import GdkPixbuf
    w, h = pixbuf.get_width(), pixbuf.get_height()
    scale = longest / max(w, h)
    sw, sh = max(8, round(w * scale)), max(8, round(h * scale))
    small = pixbuf.scale_simple(sw, sh, GdkPixbuf.InterpType.TILES)
    data = small.read_pixel_bytes().get_data()
    channels, stride = small.get_n_channels(), small.get_rowstride()
    grey = bytearray(sw * sh)
    for y in range(sh):
        row = data[y * stride:y * stride + sw * channels]
        r, g, b = row[0::channels], row[1::channels], row[2::channels]
        grey[y * sw:(y + 1) * sw] = bytes((r[i] * 77 + g[i] * 150 + b[i] * 29) >> 8 for i in range(sw))
    return bytes(grey), sw, sh
