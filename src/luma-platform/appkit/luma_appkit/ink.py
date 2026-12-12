# SPDX-License-Identifier: Apache-2.0
"""Handwriting ink, without GTK: strokes, smoothing, outlines, erasing, undo and the ink layer format.

A stroke is a centre line of samples (x, y in points, pressure 0-1, tilt 0-1, ms since the previous sample).
`StrokeBuilder` keeps every live sample as it came, with its time (no smoothing: a filter makes fast
writing lag and then jump; mouse and touch get a speed-derived pressure) and `outline()` turns a centre line into the filled shape that is drawn: variable
width with round caps for the pen and pencil, a flat chisel for the highlighter.

`InkLayer` is one note's ink, stored as a content-addressed blob (gzip of canonical JSON, "lumaink": 1).
Items never change once written: erasing adds the item's id to `erased`, a partial erase adds the pieces as
new items. So `merge(a, b)` is a union (items, erased) plus the newest move per item: commutative and
idempotent, no base version. `InkHistory` is undo/redo on top of that: undoing a stroke erases it and undoing
an erase writes copies of what was erased, so undo never needs anything a merge cannot express.
"""
from __future__ import annotations

import base64
import bisect
import functools
import gzip
import hashlib
import itertools
import json
import math
import re
import time
import uuid
from dataclasses import dataclass, field

TOOLS = ('pen', 'pencil', 'highlighter')
FORMAT = 1
_UNIT = 16  # stored positions are 1/16 pt

# tool -> (radius at no pressure, radius at full pressure, as fractions of width / 2; flat ends)
TOOL_SHAPE = {
    'pen': (0.45, 1.0, False),
    'pencil': (0.45, 0.8, False),
    'highlighter': (1.0, 1.0, True),
}
# tool -> drawn opacity; the highlighter is drawn under text where the app can, see InkCanvas(role=)
TOOL_OPACITY = {'pen': 1.0, 'pencil': 0.82, 'highlighter': 0.38}


def new_id() -> str:
    return uuid.uuid4().hex


def clock(device: str = 'local', now_ms: int | None = None) -> str:
    """A change stamp: "<unix ms>.<device>"; later stamps win when the same item is moved twice."""
    return f'{int(time.time() * 1000) if now_ms is None else int(now_ms)}.{device}'


def _clock_key(stamp: str) -> tuple[int, str]:
    ms, _, device = stamp.partition('.')
    try:
        return int(ms), device
    except ValueError:
        return 0, stamp


# ── smoothing ──────────────────────────────────────────────────────────────────────────────────────────

class OneEuro:
    """One-euro filter (Casiez et al.): strong smoothing when slow (no jitter), little lag when fast."""

    def __init__(self, min_cutoff: float = 3.0, beta: float = 0.03, d_cutoff: float = 1.0):
        self.min_cutoff, self.beta, self.d_cutoff = min_cutoff, beta, d_cutoff
        self.value = self.speed = self.t = None

    @staticmethod
    def _alpha(cutoff: float, dt: float) -> float:
        tau = 1.0 / (2 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def __call__(self, value: float, t: float) -> float:
        if self.value is None:
            self.value, self.speed, self.t = value, 0.0, t
            return value
        dt = max(1e-4, t - self.t)
        speed = (value - self.value) / dt
        a = self._alpha(self.d_cutoff, dt)
        self.speed = a * speed + (1 - a) * self.speed
        a = self._alpha(self.min_cutoff + self.beta * abs(self.speed), dt)
        self.value, self.t = a * value + (1 - a) * self.value, t
        return self.value


@dataclass
class Stroke:
    tool: str
    ink: str
    width: float
    points: tuple  # ((x, y, pressure, tilt, dt_ms), ...)
    id: str = field(default_factory=new_id)
    anchor: dict | None = None
    at: str = ''
    shape: str = ''  # a clean shape (SHAPES) the stroke was snapped to; drawn the same way

    def radius(self, pressure: float) -> float:
        lo, hi, _ = TOOL_SHAPE.get(self.tool, TOOL_SHAPE['pen'])
        # Square root: pens report light writing as 0.0-0.3 (Surface Slim Pen: median 0.22), which a straight
        # line would draw as a hairline that comes and goes with the hand; this keeps light writing solid.
        return self.width / 2 * (lo + (hi - lo) * math.sqrt(max(0.0, min(1.0, pressure))))

    def bounds(self) -> tuple[float, float, float, float]:
        # Kept once worked out: layout asks for every stroke's box on each pass (a full page has thousands).
        kept = self.__dict__.get('_box')
        if kept is not None and kept[0] is self.points and kept[1] == (self.width, self.tool):
            return kept[2]
        if not self.points:
            box = (0.0, 0.0, 0.0, 0.0)
        else:
            r = self.radius(1.0) + 1
            xs = [p[0] for p in self.points]
            ys = [p[1] for p in self.points]
            box = (min(xs) - r, min(ys) - r, max(xs) + r, max(ys) + r)
        self.__dict__['_box'] = (self.points, (self.width, self.tool), box)
        return box

    def outline(self) -> list[tuple[float, float]]:
        return outline(self.points, self.radius, flat=TOOL_SHAPE.get(self.tool, TOOL_SHAPE['pen'])[2])

    def copy(self, points=None) -> 'Stroke':
        return Stroke(self.tool, self.ink, self.width, tuple(self.points if points is None else points),
                      anchor=self.anchor, shape=self.shape)

    # the layer's item form
    def to_item(self) -> dict:
        item = {'k': 'stroke', 'tool': self.tool, 'ink': self.ink, 'w': round(self.width, 3),
                'pts': encode_points(self.points), 'at': self.at}
        if self.anchor is not None:
            item['anchor'] = self.anchor
        if self.shape:
            item['shape'] = self.shape
        return item

    @classmethod
    def from_item(cls, item_id: str, item: dict) -> 'Stroke':
        return cls(item.get('tool', 'pen'), item.get('ink', 'ink'), float(item.get('w', 2.0)),
                   decode_points(item.get('pts', '')), id=item_id, anchor=item.get('anchor'), at=item.get('at', ''),
                   shape=item.get('shape', ''))


class StrokeBuilder:
    """Feeds live samples into a stroke. `add()` is cheap enough to call for every hardware sample (240 Hz
    pens send several per frame); `points` is what the live stroke draws this frame."""

    def __init__(self, tool: str = 'pen', ink: str = 'ink', width: float = 2.0):
        self.tool, self.ink, self.width = tool, ink, width
        self.points: list[tuple] = []
        self._t = None

    def add(self, x: float, y: float, pressure: float | None = None, tilt: float = 0.0,
            t_ms: float | None = None) -> None:
        """One sample, kept as it came (only an exact repeat of the last position just updates it)."""
        t_ms = time.monotonic() * 1000 if t_ms is None else t_ms
        dt = 0 if self._t is None else max(0, int(round(t_ms - self._t)))
        last = self.points[-1] if self.points else None
        if pressure is None:  # mouse, touch: faster is thinner, as a felt-tip
            if last is None or dt <= 0:
                pressure = 0.7 if last is None else last[2]
            else:
                speed = math.hypot(x - last[0], y - last[1]) / dt  # pt per ms
                pressure = max(0.35, min(1.0, 1.0 - speed * 0.35))
                pressure = last[2] + (pressure - last[2]) * 0.5   # a made-up pressure: eased, not jumpy
        if last is not None and (x, y) == (last[0], last[1]):
            self.points[-1] = (x, y, max(last[2], pressure), tilt, last[4])
            return
        if self._t is None or t_ms >= self._t:
            self._t = t_ms
        self.points.append((x, y, pressure, tilt, dt))

    def finish(self) -> Stroke | None:
        """The stroke, or None for a tap that drew nothing."""
        if not self.points:
            return None
        if len(self.points) == 1:  # a dot
            x, y, p, tl, _ = self.points[0]
            self.points.append((x + 0.01, y, p, tl, 0))
        return Stroke(self.tool, self.ink, self.width, tuple(self.points))

    def stroke(self) -> Stroke:
        return Stroke(self.tool, self.ink, self.width, tuple(self.points), id='live')


# ── outline ─────────────────────────────────────────────────────────────────────────────────────────────

def outline(points, radius, flat: bool = False, cap_steps: int = 8) -> list[tuple[float, float]]:
    """The filled shape around a centre line: left side, end cap, right side back, start cap. Fill it with
    the nonzero (winding) rule; sharp turns overlap themselves and stay filled."""
    pts = [p for i, p in enumerate(points) if i == 0 or (p[0], p[1]) != (points[i - 1][0], points[i - 1][1])]
    if not pts:
        return []
    if len(pts) == 1:
        x, y, p = pts[0][0], pts[0][1], pts[0][2]
        r = radius(p)
        return [(x + r * math.cos(a), y + r * math.sin(a))
                for a in (2 * math.pi * i / (cap_steps * 2) for i in range(cap_steps * 2))]
    left, right, normals = [], [], []
    n = len(pts)
    reach = 0.5  # pt: neighbours closer than this give the direction no better than sensor noise
    for i in range(n):
        x, y = pts[i][:2]
        a = i - 1
        while a > 0 and abs(pts[a][0] - x) + abs(pts[a][1] - y) < reach:
            a -= 1
        b = i + 1
        while b < n - 1 and abs(pts[b][0] - x) + abs(pts[b][1] - y) < reach:
            b += 1
        ax, ay = pts[max(0, a)][:2]
        bx, by = pts[min(n - 1, b)][:2]
        dx, dy = bx - ax, by - ay
        d = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / d, dx / d
        r = radius(pts[i][2])
        left.append((x + nx * r, y + ny * r))
        right.append((x - nx * r, y - ny * r))
        normals.append((nx, ny, r))
    shape = list(left)
    if not flat:
        shape += _cap(pts[-1][:2], normals[-1], cap_steps)
    shape += right[::-1]
    if not flat:
        shape += _cap(pts[0][:2], (-normals[0][0], -normals[0][1], normals[0][2]), cap_steps)
    return shape


def _cap(centre, normal, steps):
    """Half circle from the left side round the end to the right side."""
    (cx, cy), (nx, ny, r) = centre, normal
    start = math.atan2(ny, nx)
    return [(cx + r * math.cos(start - math.pi * i / steps), cy + r * math.sin(start - math.pi * i / steps))
            for i in range(1, steps)]


# ── storage: delta varints ──────────────────────────────────────────────────────────────────────────────

def _zigzag(v: int) -> int:
    return (v << 1) ^ (v >> 63)


def _unzigzag(v: int) -> int:
    return (v >> 1) ^ -(v & 1)


def encode_points(points) -> str:
    """x, y (1/16 pt), pressure and tilt (0-255) as deltas, dt (ms) as is; zigzag varints, base64."""
    out = bytearray()
    prev = [0, 0, 0, 0]
    for x, y, p, tilt, dt in points:
        cur = [int(round(x * _UNIT)), int(round(y * _UNIT)), int(round(max(0, min(1, p)) * 255)),
               int(round(max(0, min(1, tilt)) * 255))]
        for v in [c - q for c, q in zip(cur, prev)] + [max(0, int(dt))]:
            v = _zigzag(v)
            while True:
                b = v & 0x7F
                v >>= 7
                out.append(b | (0x80 if v else 0))
                if not v:
                    break
        prev = cur
    return base64.b64encode(bytes(out)).decode('ascii')


def decode_points(text: str) -> tuple:
    data = base64.b64decode(text.encode('ascii')) if text else b''
    values, v, shift = [], 0, 0
    for b in data:
        v |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            values.append(_unzigzag(v))
            v = shift = 0
    pts, prev = [], [0, 0, 0, 0]
    for i in range(0, len(values) - 4, 5):
        prev = [q + d for q, d in zip(prev, values[i:i + 4])]
        pts.append((prev[0] / _UNIT, prev[1] / _UNIT, prev[2] / 255, prev[3] / 255, values[i + 4]))
    return tuple(pts)


# ── hit testing and erasing ─────────────────────────────────────────────────────────────────────────────

def _seg_dist(px, py, ax, ay, bx, by) -> float:
    dx, dy = bx - ax, by - ay
    L = dx * dx + dy * dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L))
    return math.hypot(px - ax - t * dx, py - ay - t * dy)


def hits(stroke: Stroke, a, b=None, radius: float = 6.0) -> bool:
    """Does an eraser of `radius` moved from a to b touch the stroke's ink?"""
    b = a if b is None else b
    x0, y0, x1, y1 = stroke.bounds()
    if max(a[0], b[0]) + radius < x0 or min(a[0], b[0]) - radius > x1 or \
       max(a[1], b[1]) + radius < y0 or min(a[1], b[1]) - radius > y1:
        return False
    pts = stroke.points
    for i, p in enumerate(pts):
        reach = radius + stroke.radius(p[2])
        if _seg_dist(p[0], p[1], a[0], a[1], b[0], b[1]) <= reach:
            return True
        if i and _seg_seg_close(pts[i - 1], p, a, b, reach):
            return True
    return False


def _seg_seg_close(p, q, a, b, reach) -> bool:
    if min(_seg_dist(a[0], a[1], p[0], p[1], q[0], q[1]), _seg_dist(b[0], b[1], p[0], p[1], q[0], q[1])) <= reach:
        return True
    # crossing segments
    def side(o, u, v):
        return (u[0] - o[0]) * (v[1] - o[1]) - (u[1] - o[1]) * (v[0] - o[0])
    return side(p, q, a) * side(p, q, b) < 0 and side(a, b, p) * side(a, b, q) < 0


def erase_partial(stroke: Stroke, a, b=None, radius: float = 6.0) -> list[Stroke] | None:
    """Cuts out what an eraser moved from a to b passes over. Returns the remaining pieces (possibly none),
    or None when the eraser missed. Cuts are interpolated onto the eraser's edge, so they are clean at any
    sample spacing."""
    b = a if b is None else b
    if not hits(stroke, a, b, radius):
        return None
    inside = lambda pt: _seg_dist(pt[0], pt[1], a[0], a[1], b[0], b[1]) <= radius
    step = max(0.25, radius / 3)
    dense = []
    for i, p in enumerate(stroke.points):
        if i:
            q = stroke.points[i - 1]
            n = int(math.hypot(p[0] - q[0], p[1] - q[1]) / step)
            for k in range(1, n + 1):
                t = k / (n + 1)
                dense.append((q[0] + (p[0] - q[0]) * t, q[1] + (p[1] - q[1]) * t,
                              q[2] + (p[2] - q[2]) * t, q[3] + (p[3] - q[3]) * t, 0))
        dense.append(p)
    pieces, cur = [], []
    for i, p in enumerate(dense):
        if inside(p):
            if cur:
                cur.append(_edge(dense[i - 1], p, inside))
                pieces.append(cur)
                cur = []
            continue
        if not cur and i and inside(dense[i - 1]):
            cur.append(_edge(p, dense[i - 1], inside))
        cur.append(p)
    if cur:
        pieces.append(cur)
    out = []
    for piece in pieces:
        if len(piece) >= 2 and sum(math.hypot(piece[k][0] - piece[k - 1][0], piece[k][1] - piece[k - 1][1])
                                   for k in range(1, len(piece))) > 0.5:
            out.append(stroke.copy(piece))
    return out


def _edge(out_pt, in_pt, inside):
    """The point between an outside and an inside sample where the eraser's edge is (bisection)."""
    lo, hi = 0.0, 1.0
    lerp = lambda t: tuple(o + (i - o) * t for o, i in zip(out_pt[:4], in_pt[:4])) + (0,)
    for _ in range(12):
        mid = (lo + hi) / 2
        if inside(lerp(mid)):
            hi = mid
        else:
            lo = mid
    return lerp(lo)


# ── the layer ───────────────────────────────────────────────────────────────────────────────────────────

# ── moving, resizing, shapes, lasso ─────────────────────────────────────────────────────────────────────

#: (a, b, c, d, e, f): x' = a x + c y + e, y' = b x + d y + f
IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
SHAPES = ('line', 'rect', 'ellipse', 'triangle', 'arrow')


def affine(scale: float = 1.0, dx: float = 0.0, dy: float = 0.0, about=(0.0, 0.0)) -> tuple:
    """Scale by `scale` about the point `about`, then move by (dx, dy)."""
    cx, cy = about
    return (scale, 0.0, 0.0, scale, cx - scale * cx + dx, cy - scale * cy + dy)


def compose(m, n) -> tuple:
    """`m` applied after `n`."""
    a, b, c, d, e, f = m
    A, B, C, D, E, F = n
    return (a * A + c * B, b * A + d * B, a * C + c * D, b * C + d * D, a * E + c * F + e, b * E + d * F + f)


def transformed(stroke: Stroke, m) -> Stroke:
    """The stroke with `m` applied to its points; the width follows the scale."""
    a, b, c, d, e, f = m
    k = math.sqrt(abs(a * d - b * c)) or 1.0
    pts = tuple((a * x + c * y + e, b * x + d * y + f, p, t, dt) for x, y, p, t, dt in stroke.points)
    return Stroke(stroke.tool, stroke.ink, stroke.width * k, pts, id=stroke.id, anchor=stroke.anchor,
                  at=stroke.at, shape=stroke.shape)


def inside(polygon, x: float, y: float) -> bool:
    """Even-odd point in polygon (a lasso's samples, closed implicitly)."""
    hit = False
    n = len(polygon)
    for i in range(n):
        (ax, ay), (bx, by) = polygon[i][:2], polygon[i - 1][:2]
        if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
            hit = not hit
    return hit


def encircled(stroke: Stroke, polygon, share: float = 0.6) -> bool:
    """Does a lasso hold the stroke: at least `share` of its samples inside?"""
    if len(polygon) < 3 or not stroke.points:
        return False
    n = sum(1 for p in stroke.points if inside(polygon, p[0], p[1]))
    return n >= share * len(stroke.points)


def _path_length(xy) -> float:
    return sum(math.hypot(xy[i][0] - xy[i - 1][0], xy[i][1] - xy[i - 1][1]) for i in range(1, len(xy)))


def _simplify(xy, eps: float) -> list:
    """Douglas-Peucker: the corners of a hand-drawn polyline."""
    if len(xy) < 3:
        return list(xy)
    (ax, ay), (bx, by) = xy[0], xy[-1]
    far, at = -1.0, 0
    for i in range(1, len(xy) - 1):
        d = _seg_dist(xy[i][0], xy[i][1], ax, ay, bx, by)
        if d > far:
            far, at = d, i
    if far <= eps:
        return [xy[0], xy[-1]]
    return _simplify(xy[:at + 1], eps)[:-1] + _simplify(xy[at:], eps)


def _to_edges(xy, corners, closed: bool) -> float:
    """Mean distance from the samples to the polygon through `corners`."""
    edges = list(zip(corners, corners[1:] + (corners[:1] if closed else [])))
    return sum(min(_seg_dist(x, y, a[0], a[1], b[0], b[1]) for a, b in edges) for x, y in xy) / len(xy)


def recognize(points, tolerance: float = 0.06) -> tuple[str, list] | None:
    """What a hand-drawn centre line was meant to be: (shape, geometry) or None.
    line: [start, end]; rect: [top-left, bottom-right]; ellipse: [centre, (rx, ry)];
    triangle: three corners; arrow: [tail, tip, barb, barb]. `tolerance` is the mean error allowed,
    as a share of the drawing's size."""
    xy = [(p[0], p[1]) for p in points]
    if len(xy) < 3:
        return None
    xs, ys = [p[0] for p in xy], [p[1] for p in xy]
    x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
    w, h = x1 - x0, y1 - y0
    size = math.hypot(w, h)
    if size < 12:
        return None
    allowed = tolerance * size
    start, end = xy[0], xy[-1]
    chord = math.hypot(end[0] - start[0], end[1] - start[1])
    if chord >= 0.9 * size and max(_seg_dist(x, y, *start, *end) for x, y in xy) <= max(2.0, 0.05 * chord):
        return 'line', [start, end]
    if chord <= 0.2 * _path_length(xy):  # closed
        cx, cy, rx, ry = (x0 + x1) / 2, (y0 + y1) / 2, max(w / 2, 1.0), max(h / 2, 1.0)
        fits = []
        fits.append((sum(abs(math.hypot((x - cx) / rx, (y - cy) / ry) - 1) * min(rx, ry) for x, y in xy) / len(xy),
                     'ellipse', [(cx, cy), (rx, ry)]))
        box = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        fits.append((_to_edges(xy, box, True) * 1.15, 'rect', [(x0, y0), (x1, y1)]))
        corners = _simplify(xy, 0.12 * size)
        if len(corners) >= 4 and math.hypot(corners[0][0] - corners[-1][0], corners[0][1] - corners[-1][1]) < 0.2 * size:
            corners = corners[:-1]
        if len(corners) == 3:
            fits.append((_to_edges(xy, corners, True), 'triangle', [tuple(c) for c in corners]))
        err, shape, geometry = min(fits, key=lambda f: f[0])
        return (shape, geometry) if err <= allowed else None
    corners = _simplify(xy, 0.1 * size)
    if len(corners) in (3, 4):
        tail, tip, barb = corners[0], corners[1], corners[2]
        shaft = math.hypot(tip[0] - tail[0], tip[1] - tail[1])
        back = math.hypot(barb[0] - tip[0], barb[1] - tip[1])
        if shaft > 0 and 0.08 * shaft <= back <= 0.5 * shaft:
            ux, uy = (tip[0] - tail[0]) / shaft, (tip[1] - tail[1]) / shaft
            vx, vy = (barb[0] - tip[0]) / back, (barb[1] - tip[1]) / back
            if -0.97 <= ux * vx + uy * vy <= -0.5:  # the barb turns back 15-60 degrees off the shaft
                c, s = math.cos(math.radians(28)), math.sin(math.radians(28))
                head = [(tip[0] - back * (ux * c - side * uy * s), tip[1] - back * (uy * c + side * ux * s))
                        for side in (1, -1)]
                return 'arrow', [tail, tip] + head
    return None


def _along(corners, step: float = 2.0) -> list:
    out = [corners[0]]
    for (ax, ay), (bx, by) in zip(corners, corners[1:]):
        n = max(1, int(math.hypot(bx - ax, by - ay) / step))
        out += [(ax + (bx - ax) * i / n, ay + (by - ay) * i / n) for i in range(1, n + 1)]
    return out


def shape_points(shape: str, geometry, pressure: float = 0.7) -> tuple:
    """Clean samples for a shape (see `recognize` for the geometry)."""
    if shape == 'ellipse':
        (cx, cy), (rx, ry) = geometry
        n = max(24, int(math.pi * (rx + ry) / 2))
        xy = [(cx + rx * math.cos(2 * math.pi * i / n), cy + ry * math.sin(2 * math.pi * i / n)) for i in range(n + 1)]
    elif shape == 'rect':
        (x0, y0), (x1, y1) = geometry
        xy = _along([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)])
    elif shape == 'triangle':
        xy = _along(list(geometry) + [geometry[0]])
    elif shape == 'arrow':
        tail, tip, a, b = geometry
        xy = _along([tail, tip, a]) + _along([tip, b])[1:]
    else:
        xy = _along(list(geometry))
    return tuple((x, y, pressure, 0.0, 0) for x, y in xy)


def snap(stroke: Stroke, straight: bool = False) -> Stroke | None:
    """The stroke as the clean shape it looks like (held still at the end of a stroke, or the Shapes tool),
    or None. `straight`: anything not recognised becomes a line from its start to its end."""
    found = recognize(stroke.points)
    if found is None:
        if not straight or len(stroke.points) < 2:
            return None
        found = ('line', [stroke.points[0][:2], stroke.points[-1][:2]])
    pressures = sorted(p[2] for p in stroke.points)
    clean = stroke.copy(shape_points(found[0], found[1], pressures[len(pressures) // 2]))
    clean.shape = found[0]
    return clean


_ITEMS = '\x00items\x00'   # stands in for the items while the rest of a layer is encoded (see to_blob)


def _frozen(item: dict) -> dict:
    """A copy of an item that later changes to it (an anchor updated in place) do not reach."""
    copy = dict(item)
    if 'anchor' in copy:
        copy['anchor'] = json.loads(json.dumps(copy['anchor']))
    return copy


class InkLayer:
    """One note's ink. See the module docstring for the merge rule."""

    def __init__(self, id: str | None = None, layout: str = 'scroll', paper: str = 'plain', size: str = 'a4',
                 width: float = 0.0, device: str = 'local'):
        self.id = id or str(uuid.uuid4())
        self.layout, self.paper, self.size, self.width = layout, paper, size, width
        self.paper_colour = ''  # '' = follows light and dark; else one of PAPER_COLOURS or '#rrggbb' (kept only when set)
        self.view_at = ''  # clock of the last layout/paper/size choice ('' = never chosen)
        # Which layout the text's placed blocks belong to ('' = the current one), and each other layout's
        # own block places, kept while it is not shown: {'canvas'|'pages': [[offset, ctx, x, y, w], ...]}.
        # A Canvas keeps its board when the note is read as Pages or Scroll. Carried with the view choice.
        self.places_for = ''
        self.places_kept: dict[str, list] = {}
        self.device = device
        self.items: dict[str, dict] = {}
        self.erased: dict[str, str] = {}
        self.moved: dict[str, list] = {}
        self._strokes: dict[str, Stroke] = {}
        self._shown: dict[str, tuple] = {}
        self._order = None  # (items/erased key, visible ids in drawing order)

    def add(self, stroke: Stroke, stamp: str | None = None) -> str:
        stroke.at = stamp or clock(self.device)
        item = self.items[stroke.id] = stroke.to_item()
        # what this device shows is what every device decodes
        self._strokes[stroke.id] = Stroke.from_item(stroke.id, item)
        return stroke.id

    def erase(self, ids, stamp: str | None = None) -> None:
        stamp = stamp or clock(self.device)
        for i in ids:
            if i in self.items:
                self.erased.setdefault(i, stamp)

    def base(self, item_id: str) -> Stroke:
        """The stroke as written, before any move."""
        s = self._strokes.get(item_id)
        if s is None:
            s = self._strokes[item_id] = Stroke.from_item(item_id, self.items[item_id])
        return s

    def stroke(self, item_id: str) -> Stroke:
        """The stroke as shown: moved and resized by its entry in `moved`."""
        mv = self.moved.get(item_id)
        if not mv:
            return self.base(item_id)
        key = tuple(mv)
        shown = self._shown.get(item_id)
        if shown is None or shown[0] != key:
            shown = self._shown[item_id] = (key, transformed(self.base(item_id), tuple(mv[1:7])))
        return shown[1]

    def matrix(self, item_id: str) -> tuple:
        mv = self.moved.get(item_id)
        return tuple(mv[1:7]) if mv else IDENTITY

    def set_matrix(self, item_id: str, m, stamp: str | None = None) -> None:
        if item_id in self.items:
            self.moved[item_id] = [stamp or clock(self.device), *(round(v, 4) for v in m)]

    def move(self, ids, m, stamp: str | None = None) -> None:
        """Move/resize items by the affine `m` (in their own frames), on top of earlier moves."""
        stamp = stamp or clock(self.device)
        for i in ids:
            self.set_matrix(i, compose(m, self.matrix(i)), stamp)

    def ids(self) -> list[str]:
        """Visible strokes' ids in drawing order (oldest first). The list is shared: do not change it."""
        # Kept until an item is added or erased (items never change their stamp once written; a merge or a
        # load brings new dicts): drawing and layout ask for it several times per stroke.
        key = (id(self.items), len(self.items), id(self.erased), len(self.erased))
        order = getattr(self, '_order', None)
        if order is not None and order[0] != key:
            was = order[0]
            if key[0] == was[0] and key[2:] == was[2:] and key[1] > was[1]:
                # only added since (a dict keeps insertion order: the new ones are its last keys)
                ids, keys = list(order[1]), list(order[2])
                for i in list(itertools.islice(reversed(self.items), key[1] - was[1]))[::-1]:
                    it = self.items[i]
                    if i in self.erased or it.get('k') != 'stroke':
                        continue
                    k = (_clock_key(it.get('at', '')), i)
                    at = len(keys) if not keys or k >= keys[-1] else bisect.bisect(keys, k)
                    ids.insert(at, i)
                    keys.insert(at, k)
                order = self._order = (key, ids, keys)
            else:
                order = None
        if order is None:
            live = sorted((_clock_key(it.get('at', '')), i) for i, it in self.items.items()
                          if i not in self.erased and it.get('k') == 'stroke')
            order = self._order = (key, [i for _k, i in live], live)
        return order[1]

    def strokes(self) -> list[Stroke]:
        """Visible strokes in drawing order (oldest first)."""
        return [self.stroke(i) for i in self.ids()]

    LAYOUTS = ('scroll', 'pages', 'canvas')
    PAPERS = ('plain', 'lines', 'grid', 'dots')
    SIZES = ('a4', 'letter')
    #: The paper's colour ('' follows light and dark). Older builds read past the key (from_json takes
    #: only what it knows); a save by one drops it, and a merge then prefers the copy that has it.
    PAPER_COLOURS = ('', 'white', 'cream', 'grey', 'dark')
    _PAPER_HEX = re.compile(r'#[0-9a-f]{6}')

    @classmethod
    def paper_colour_ok(cls, value) -> bool:
        """A preset name or a custom '#rrggbb' (lower case; builds before custom colours read past it)."""
        return isinstance(value, str) and (value in cls.PAPER_COLOURS or cls._PAPER_HEX.fullmatch(value) is not None)

    def set_view(self, layout: str | None = None, paper: str | None = None, size: str | None = None,
                 stamp: str | None = None, paper_colour: str | None = None) -> None:
        """Choose the note's layout, paper, page size or paper colour; the latest choice wins in a merge."""
        if isinstance(paper_colour, str) and paper_colour.startswith('#'):
            paper_colour = paper_colour.lower()
        for value, allowed in ((layout, self.LAYOUTS), (paper, self.PAPERS), (size, self.SIZES)):
            if value is not None and value not in allowed:
                raise ValueError(f'{value!r} is not one of {allowed}')
        if paper_colour is not None and not self.paper_colour_ok(paper_colour):
            raise ValueError(f'{paper_colour!r} is not one of {self.PAPER_COLOURS} or #rrggbb')
        self.layout = layout or self.layout
        self.paper = paper or self.paper
        self.size = size or self.size
        if paper_colour is not None:
            self.paper_colour = paper_colour
        self.view_at = stamp or clock(self.device)

    def merge(self, other: 'InkLayer') -> 'InkLayer':
        """The union of two saves of one layer. Order-independent: a.merge(b) and b.merge(a) write the same
        bytes, so two devices merging the same pair agree on one blob (no ping-pong of snapshots)."""
        def view_key(layer):
            # same choice (stamp), one copy saved by a build without paper colours: the copy with one wins
            return (_clock_key(layer.view_at), layer.view_at, layer.paper_colour != '', layer.layout, layer.paper,
                    layer.size, layer.width, layer.paper_colour)
        view, rest = (other, self) if view_key(other) > view_key(self) else (self, other)
        ids = [i for i in (self.id, other.id) if i]
        m = InkLayer(min(ids) if ids else None, view.layout, view.paper, view.size,
                     view.width or rest.width, self.device)
        m.view_at = view.view_at
        m.paper_colour = view.paper_colour
        m.places_for = view.places_for
        m.places_kept = json.loads(json.dumps(view.places_kept))

        def later(a, b, key):
            return b if (key(b), json.dumps(b, sort_keys=True)) > (key(a), json.dumps(a, sort_keys=True)) else a
        for src in (self.items, other.items):
            for i, item in src.items():
                # items never change once written; a damaged copy still resolves the same way everywhere
                m.items[i] = later(m.items[i], item, lambda _v: 0) if i in m.items else item
        for src in (self.erased, other.erased):
            for i, st in src.items():
                # the earliest erase stands
                m.erased[i] = st if i not in m.erased else min(
                    (m.erased[i], st), key=lambda v: (_clock_key(v), v))
        for src in (self.moved, other.moved):
            for i, mv in src.items():
                m.moved[i] = list(mv) if i not in m.moved else list(later(m.moved[i], mv, lambda v: _clock_key(v[0])))
        return m

    def to_json(self) -> dict:
        return {'lumaink': FORMAT, 'id': self.id, 'layout': self.layout, 'paper': self.paper, 'size': self.size,
                'width': self.width, 'items': self.items, 'erased': self.erased, 'moved': self.moved,
                **({'view_at': self.view_at} if self.view_at else {}),
                **({'paper_colour': self.paper_colour} if self.paper_colour else {}),
                **({'places_for': self.places_for} if self.places_for else {}),
                **({'places_kept': self.places_kept} if self.places_kept else {})}

    def to_blob(self) -> bytes:
        # The same bytes as json.dumps(self.to_json(), sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        # gzipped, but each item is encoded once and kept while it stays equal (a full page has thousands and
        # is saved every few seconds while writing), and an unchanged text is not compressed again.
        dump = functools.partial(json.dumps, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        kept = getattr(self, '_item_json', None)
        if kept is None:
            kept = self._item_json = {}
        parts, fresh = [], {}
        for i in sorted(self.items):
            item = self.items[i]
            hit = kept.get(i)
            if hit is None or hit[0] != item:
                hit = (_frozen(item), dump(item))
            fresh[i] = hit
            parts.append(dump(i) + ':' + hit[1])
        self._item_json = fresh
        text = dump({**self.to_json(), 'items': _ITEMS}).replace(dump(_ITEMS), '{' + ','.join(parts) + '}', 1)
        last = getattr(self, '_blob', None)
        if last is not None and last[0] == text:
            return last[1]
        blob = gzip.compress(text.encode('utf-8'), mtime=0)
        self._blob = (text, blob)
        return blob

    def blob_name(self) -> str:
        return hashlib.sha256(self.to_blob()).hexdigest() + '.ink'

    @classmethod
    def from_json(cls, data: dict, device: str = 'local') -> 'InkLayer':
        if data.get('lumaink') != FORMAT:
            raise ValueError('not a lumaink 1 layer')
        layer = cls(data.get('id'), data.get('layout', 'scroll'), data.get('paper', 'plain'),
                    data.get('size', 'a4'), float(data.get('width', 0.0)), device)
        layer.items = dict(data.get('items', {}))
        layer.erased = dict(data.get('erased', {}))
        layer.moved = {k: list(v) for k, v in data.get('moved', {}).items()}
        layer.view_at = str(data.get('view_at', ''))
        colour = data.get('paper_colour', '')
        layer.paper_colour = colour if cls.paper_colour_ok(colour) else ''   # a newer build's colour: follow light/dark
        owner = data.get('places_for', '')
        layer.places_for = owner if owner in ('canvas', 'pages') else ''
        kept = data.get('places_kept', {})
        layer.places_kept = ({k: [list(p) for p in v if isinstance(p, list) and len(p) == 5]
                              for k, v in kept.items() if k in ('canvas', 'pages') and isinstance(v, list)}
                             if isinstance(kept, dict) else {})
        return layer

    @classmethod
    def from_blob(cls, blob: bytes, device: str = 'local') -> 'InkLayer':
        return cls.from_json(json.loads(gzip.decompress(blob).decode('utf-8')), device)


class InkHistory:
    """Undo and redo for one layer. A step is what one gesture did: strokes added, strokes erased (a
    partial erase is both). Undoing a step erases what it added and writes copies of what it erased; the
    inverse step goes on the other stack, so redo is the same operation."""

    def __init__(self, layer: InkLayer, limit: int = 200):
        self.layer, self.limit = layer, limit
        self.undo_steps: list[dict] = []
        self.redo_steps: list[dict] = []
        self._open: dict | None = None
        self._alias: dict[str, str] = {}  # an erased item -> the copy that undo brought back

    def begin(self) -> None:
        if self._open is None:
            self._open = {'added': [], 'erased': [], 'moved': []}

    def commit(self) -> None:
        step, self._open = self._open, None
        if step and (step['added'] or step['erased'] or step['moved'] or step.get('calls')):
            self.undo_steps.append(step)
            del self.undo_steps[:-self.limit]
            self.redo_steps.clear()

    def _apply(self, fn):
        auto = self._open is None
        if auto:
            self.begin()
        try:
            return fn(self._open)
        finally:
            if auto:
                self.commit()

    def draw(self, stroke: Stroke) -> str:
        def run(step):
            sid = self.layer.add(stroke)
            step['added'].append(sid)
            return sid
        return self._apply(run)

    def erase(self, ids) -> None:
        def run(step):
            gone = [i for i in ids if i in self.layer.items and i not in self.layer.erased]
            self.layer.erase(gone)
            for i in gone:
                if i in step['added']:  # drawn and rubbed out in the same gesture
                    step['added'].remove(i)
                else:
                    step['erased'].append(i)
        self._apply(run)

    def split(self, stroke_id: str, pieces: list[Stroke]) -> None:
        """A partial erase: the stroke goes, its remaining pieces come in, as one step."""
        def run(step):
            self.erase([stroke_id])
            for p in pieces:
                step['added'].append(self.layer.add(p))
        self._apply(run)

    def move(self, ids, m) -> None:
        """Move/resize strokes by `m` (each in its own frame; see InkLayer.move) as one step."""
        def run(step):
            for i in ids:
                i = self._current(i)
                if i in self.layer.items and i not in self.layer.erased:
                    before = self.layer.matrix(i)
                    self.layer.move([i], m)
                    step['moved'].append((i, before, self.layer.matrix(i)))
        self._apply(run)

    def record(self, undo, redo) -> None:
        """A step the app made outside the layer's items (a layout change that re-anchored ink): undo
        calls `undo()`, redo calls `redo()`. It joins the open step, if any."""
        def run(step):
            step.setdefault('calls', []).append((undo, redo))
        self._apply(run)

    def _current(self, item_id: str) -> str:
        while item_id in self._alias:
            item_id = self._alias[item_id]
        return item_id

    def _invert(self, step: dict) -> dict:
        self.layer.erase([self._current(i) for i in step['added']])
        restored = []
        for i in step['erased']:
            i = self._current(i)
            new = self.layer.add(self.layer.base(i).copy())
            if i in self.layer.moved:
                self.layer.set_matrix(new, self.layer.matrix(i))
            self._alias[i] = new
            restored.append(new)
        moved = []
        for i, before, after in step.get('moved', ()):
            i = self._current(i)
            self.layer.set_matrix(i, before)
            moved.append((i, after, before))
        calls = [(redo, undo) for undo, redo in reversed(step.get('calls', ()))]
        for _redo, undo in calls:
            undo()
        return {'added': restored, 'erased': [self._current(i) for i in step['added']], 'moved': moved,
                'calls': calls}

    def can_undo(self) -> bool:
        return bool(self.undo_steps)

    def can_redo(self) -> bool:
        return bool(self.redo_steps)

    def undo(self) -> bool:
        self.commit()
        if not self.undo_steps:
            return False
        self.redo_steps.append(self._invert(self.undo_steps.pop()))
        return True

    def redo(self) -> bool:
        self.commit()
        if not self.redo_steps:
            return False
        self.undo_steps.append(self._invert(self.redo_steps.pop()))
        return True
