# SPDX-License-Identifier: Apache-2.0
"""Handwriting ink, without GTK: strokes, smoothing, outlines, erasing, undo and the ink layer format.

A stroke is a centre line of samples (x, y in points, pressure 0-1, tilt 0-1, ms since the previous sample).
`StrokeBuilder` smooths live input (one-euro filter on position, eased pressure; mouse and touch get a
speed-derived pressure) and `outline()` turns a centre line into the filled shape that is drawn: variable
width with round caps for the pen and pencil, a flat chisel for the highlighter.

`InkLayer` is one note's ink, stored as a content-addressed blob (gzip of canonical JSON, "lumaink": 1).
Items never change once written: erasing adds the item's id to `erased`, a partial erase adds the pieces as
new items. So `merge(a, b)` is a union (items, erased) plus the newest move per item: commutative and
idempotent, no base version. `InkHistory` is undo/redo on top of that: undoing a stroke erases it and undoing
an erase writes copies of what was erased, so undo never needs anything a merge cannot express.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json
import math
import time
import uuid
from dataclasses import dataclass, field

TOOLS = ('pen', 'pencil', 'highlighter')
FORMAT = 1
_UNIT = 16  # stored positions are 1/16 pt

# tool -> (radius at no pressure, radius at full pressure, as fractions of width / 2; flat ends)
TOOL_SHAPE = {
    'pen': (0.3, 1.0, False),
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

    def radius(self, pressure: float) -> float:
        lo, hi, _ = TOOL_SHAPE.get(self.tool, TOOL_SHAPE['pen'])
        return self.width / 2 * (lo + (hi - lo) * max(0.0, min(1.0, pressure)))

    def bounds(self) -> tuple[float, float, float, float]:
        if not self.points:
            return (0.0, 0.0, 0.0, 0.0)
        r = self.radius(1.0) + 1
        xs = [p[0] for p in self.points]
        ys = [p[1] for p in self.points]
        return (min(xs) - r, min(ys) - r, max(xs) + r, max(ys) + r)

    def outline(self) -> list[tuple[float, float]]:
        return outline(self.points, self.radius, flat=TOOL_SHAPE.get(self.tool, TOOL_SHAPE['pen'])[2])

    def copy(self, points=None) -> 'Stroke':
        return Stroke(self.tool, self.ink, self.width, tuple(self.points if points is None else points),
                      anchor=self.anchor)

    # the layer's item form
    def to_item(self) -> dict:
        item = {'k': 'stroke', 'tool': self.tool, 'ink': self.ink, 'w': round(self.width, 3),
                'pts': encode_points(self.points), 'at': self.at}
        if self.anchor is not None:
            item['anchor'] = self.anchor
        return item

    @classmethod
    def from_item(cls, item_id: str, item: dict) -> 'Stroke':
        return cls(item.get('tool', 'pen'), item.get('ink', 'ink'), float(item.get('w', 2.0)),
                   decode_points(item.get('pts', '')), id=item_id, anchor=item.get('anchor'), at=item.get('at', ''))


class StrokeBuilder:
    """Feeds live samples into a stroke. `add()` is cheap enough to call for every hardware sample (240 Hz
    pens send several per frame); `points` is what the live stroke draws this frame."""

    MIN_STEP = 0.35  # points; closer samples only update pressure

    def __init__(self, tool: str = 'pen', ink: str = 'ink', width: float = 2.0):
        self.tool, self.ink, self.width = tool, ink, width
        self.points: list[tuple] = []
        self._fx, self._fy = OneEuro(), OneEuro()
        self._p = None
        self._raw = None
        self._t = None

    def add(self, x: float, y: float, pressure: float | None = None, tilt: float = 0.0,
            t_ms: float | None = None) -> None:
        t_ms = time.monotonic() * 1000 if t_ms is None else t_ms
        dt = 0 if self._t is None else max(0, int(round(t_ms - self._t)))
        if pressure is None:  # mouse, touch: faster is thinner, as a felt-tip
            if self._raw is None or dt <= 0:
                pressure = 0.7
            else:
                speed = math.hypot(x - self._raw[0], y - self._raw[1]) / max(1, dt)  # pt per ms
                pressure = max(0.35, min(1.0, 1.0 - speed * 0.35))
        self._p = pressure if self._p is None else self._p + (pressure - self._p) * 0.5
        self._raw, self._t = (x, y), t_ms
        sx, sy = self._fx(x, t_ms / 1000), self._fy(y, t_ms / 1000)
        if self.points and math.hypot(sx - self.points[-1][0], sy - self.points[-1][1]) < self.MIN_STEP:
            last = self.points[-1]
            self.points[-1] = (last[0], last[1], self._p, tilt, last[4])
            return
        self.points.append((sx, sy, self._p, tilt, dt))

    def finish(self) -> Stroke | None:
        """Ends where the pen lifted (the filter lags a little) and returns the stroke, or None for a tap
        that drew nothing."""
        if self._raw is not None and self.points:
            last = self.points[-1]
            if math.hypot(self._raw[0] - last[0], self._raw[1] - last[1]) >= self.MIN_STEP:
                self.points.append((self._raw[0], self._raw[1], self._p, last[3], 0))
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
    for i in range(n):
        ax, ay = pts[max(0, i - 1)][:2]
        bx, by = pts[min(n - 1, i + 1)][:2]
        dx, dy = bx - ax, by - ay
        d = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / d, dx / d
        r = radius(pts[i][2])
        x, y = pts[i][:2]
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

class InkLayer:
    """One note's ink. See the module docstring for the merge rule."""

    def __init__(self, id: str | None = None, layout: str = 'scroll', paper: str = 'plain', size: str = 'a4',
                 width: float = 0.0, device: str = 'local'):
        self.id = id or str(uuid.uuid4())
        self.layout, self.paper, self.size, self.width = layout, paper, size, width
        self.device = device
        self.items: dict[str, dict] = {}
        self.erased: dict[str, str] = {}
        self.moved: dict[str, list] = {}
        self._strokes: dict[str, Stroke] = {}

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

    def stroke(self, item_id: str) -> Stroke:
        s = self._strokes.get(item_id)
        if s is None:
            s = self._strokes[item_id] = Stroke.from_item(item_id, self.items[item_id])
        return s

    def strokes(self) -> list[Stroke]:
        """Visible strokes in drawing order (oldest first)."""
        live = [i for i, it in self.items.items() if i not in self.erased and it.get('k') == 'stroke']
        live.sort(key=lambda i: (_clock_key(self.items[i].get('at', '')), i))
        return [self.stroke(i) for i in live]

    def merge(self, other: 'InkLayer') -> 'InkLayer':
        m = InkLayer(self.id, self.layout, self.paper, self.size, self.width or other.width, self.device)
        m.items = {**other.items, **self.items}
        for src in (self.erased, other.erased):
            for i, st in src.items():
                if i not in m.erased or _clock_key(st) < _clock_key(m.erased[i]):
                    m.erased[i] = st
        for src in (self.moved, other.moved):
            for i, mv in src.items():
                if i not in m.moved or _clock_key(mv[0]) > _clock_key(m.moved[i][0]):
                    m.moved[i] = list(mv)
        return m

    def to_json(self) -> dict:
        return {'lumaink': FORMAT, 'id': self.id, 'layout': self.layout, 'paper': self.paper, 'size': self.size,
                'width': self.width, 'items': self.items, 'erased': self.erased, 'moved': self.moved}

    def to_blob(self) -> bytes:
        text = json.dumps(self.to_json(), sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        return gzip.compress(text.encode('utf-8'), mtime=0)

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

    def begin(self) -> None:
        if self._open is None:
            self._open = {'added': [], 'erased': []}

    def commit(self) -> None:
        step, self._open = self._open, None
        if step and (step['added'] or step['erased']):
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

    def _invert(self, step: dict) -> dict:
        self.layer.erase(step['added'])
        restored = []
        for i in step['erased']:
            copy = self.layer.stroke(i).copy()
            restored.append(self.layer.add(copy))
        return {'added': restored, 'erased': list(step['added'])}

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
