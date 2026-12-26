# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Murat Angin
"""Offline recognition and physical keyboard geometry. Never writes input traces."""

import ctypes as c
import gettext
import json
import math
import os
from pathlib import Path
from statistics import median

BASE = Path(__file__).resolve().parent
tr = gettext.translation(
    "titan-swipe", localedir=BASE / "locale", fallback=True
).gettext
CONFIG = (
    Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "titan-glide"
)
ROWS = [
    list("qwertyuiop"),
    list("asdfghjkl") + ["⌫"],
    ["Alt"] + list("zxcvbnm") + ["Sym", "↵"],
]
KEYS = {k: (i, j) for j, row in enumerate(ROWS) for i, k in enumerate(row)}
TARGETS = "qtpaglzvm"
SPECIALS = ["⇧", "○", "◁", tr("Space"), "□", "Fn", "⇧"]
BOUNDARIES = (1.2, 2.4, 3.6, 6.4, 7.6, 8.8, 10.0)
FOLD = str.maketrans("çğıöşüâîû", "cgiosuaiu", "'’")


def fold(word):
    return word.lower().translate(FOLD)


def saved(name, default):
    try:
        return json.loads((CONFIG / name).read_text())
    except (ValueError, OSError):
        return default


def save(name, value):
    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest = CONFIG / name
    tmp = CONFIG / (name + f".{os.getpid()}.tmp")
    with tmp.open("x") as f:
        json.dump(value, f)
    os.chmod(tmp, 0o600)
    tmp.replace(dest)


def key_at(x, y):
    if not (-0.68 <= x <= 9.68 and -0.68 <= y <= 3.68):
        return ""
    if y >= 2.5:
        return next((k for k, lim in zip(SPECIALS, BOUNDARIES) if x + 0.5 < lim), "⇧")
    key = ROWS[max(0, int(y + 0.5))][min(9, max(0, int(x + 0.5)))]
    return key.upper() if len(key) == 1 else key


def fit(samples):
    # Fit a 2-D affine inverse including axis reversal and skew. Reject bad taps.
    if len(samples) != len(TARGETS):
        raise ValueError(tr("Missing samples"))
    xs, ys = zip(*samples)
    if not all(0 <= x <= 1080 and 0 <= y <= 600 for x, y in samples):
        raise ValueError(tr("Outside sensor range"))

    def mean(v):
        return sum(v) / len(v)

    mx, my = mean(xs), mean(ys)
    xx = [x - mx for x in xs]
    yy = [y - my for y in ys]

    def dot(x, y):
        return sum(a * b for a, b in zip(x, y))

    a, b, d = dot(xx, xx), dot(xx, yy), dot(yy, yy)
    det = a * d - b * b
    if det < 1e8:
        raise ValueError(tr("Keys too close together"))

    def axis(v):
        u, w = dot(xx, v), dot(yy, v)
        i, j = (u * d - w * b) / det, (w * a - u * b) / det
        return i, j, mean(v) - i * mx - j * my

    h, v = zip(*(KEYS[k] for k in TARGETS))
    model = axis(h) + axis(v)
    err = [
        math.dist(project(model, x, y), KEYS[k]) for k, (x, y) in zip(TARGETS, samples)
    ]
    if max(err) > 0.49 or mean(err) > 0.28:
        raise ValueError(tr("Key centers did not match"))
    return model


DEFAULT = (1 / 108, 0, -0.5, 0, 1 / 150, -0.5)


def load_model():
    try:
        return fit(saved("centers.json", []))
    except (ValueError, TypeError, ArithmeticError):
        return None


def project(m, x, y):
    a, b, c, d, e, f = m
    return a * x + b * y + c, d * x + e * y + f


def tap(pts):
    if not pts:
        raise ValueError(tr("Tap again"))
    x, y = zip(*pts)
    p = median(x), median(y)
    if max(math.dist(q, p) for q in pts) > 52:
        raise ValueError(tr("Touch without sliding"))
    return p


def position_line(line, m):
    out = []
    for x, y in line:
        p = project(m, x, y)
        if not out or math.dist(p, out[-1]) > 0.058:
            out.append(p)
    return out


def touched(pts):
    keys = []
    for x, y in pts:
        k = key_at(x, y)
        if k and (not keys or k != keys[-1]):
            keys.append(k)
    return keys


class Match(c.Structure):
    _fields_ = [("cost", c.c_float), ("index", c.c_int)]


class Decoder:
    def __init__(self, lang):
        if lang not in ("en", "tr"):
            raise ValueError(lang)
        self.lang = lang
        self.lib = L = c.CDLL(str(BASE / "libdecode.so"))
        L.create.restype = c.c_void_p
        L.release.argtypes = [c.c_void_p]
        L.release.restype = None
        L.add_word.argtypes = [c.c_void_p, c.c_char_p, c.c_int, c.c_float]
        L.rank_trace.argtypes = [
            c.c_void_p,
            c.POINTER(c.c_float),
            c.c_int,
            c.POINTER(Match),
            c.c_int,
        ]
        self.model = L.create()
        if not self.model:
            raise MemoryError()
        self.words = []
        words = {}
        for l in (BASE / (lang + ".tsv")).read_text().splitlines():
            z, w = l.split("\t")
            words[w] = int(z) / 100
        common = "linux keyboard swipe titan luma wayland"
        for w in common.split():
            words[w] = max(4.4, words.get(w, 0))
        for w in personal_words(lang):
            words[w] = 5.65
        for w, z in words.items():
            s = fold(w)
            if not s.isascii():
                continue
            rc = L.add_word(self.model, s.encode(), len(self.words), z)
            if rc < 0:
                raise ValueError("full")
            if rc:
                self.words.append(w)

    def __del__(self):
        if getattr(self, "model", None):
            self.lib.release(self.model)

    def rank(self, pts, k=4):
        if not 2 <= len(pts) <= 1024:
            return []
        p = (c.c_float * (len(pts) * 2))(*(a for x, y in pts for a in (x, 1.15 * y)))
        out = (Match * k)()
        n = self.lib.rank_trace(self.model, p, len(pts), out, k)
        return [(self.words[m.index], m.cost) for m in out[:n]]

    def predict(self, line, model, elapsed):
        if not 48 <= elapsed <= 5000 or len(line) < 3:
            return []
        pts = position_line(line, model)
        if not pts:
            return []
        if any(not (-0.82 <= x <= 9.82 and -0.82 <= y <= 2.72) for x, y in pts):
            return []
        if len(pts) < 2 or max(math.dist(p, pts[0]) for p in pts) < 0.64:
            return []
        if len(pts) > 4:
            pts = (
                [pts[0]]
                + [
                    ((a[0] + 2 * b[0] + d[0]) / 4, (a[1] + 2 * b[1] + d[1]) / 4)
                    for a, b, d in zip(pts, pts[1:], pts[2:])
                ]
                + [pts[-1]]
            )
        return self.rank(pts)


def personal_words(lang):
    entries = saved("words-" + lang + ".json", [])
    return (
        [w for w in entries[:1000] if isinstance(w, str) and valid_word(w, lang)]
        if isinstance(entries, list)
        else []
    )


def valid_word(w, lang):
    s = fold(w)
    return (
        2 <= len(w) <= 24
        and len(set(s)) > 1
        and s.isascii()
        and s.isalpha()
        and all(
            ch in "abcdefghijklmnopqrstuvwxyz'" + ("çğıöşüâîû" if lang == "tr" else "")
            for ch in w
        )
    )


def case(s, lang, upper):
    if not upper:
        return "I" if s == "i" and lang == "en" else s
    return ("İ" if lang == "tr" and s[0] == "i" else s[0].upper()) + s[1:]


def matches(dec, line, model, elapsed):
    # Dwell gives access to single letter words without a physical key press.
    if len(line) and 280 <= elapsed <= 850:
        p = position_line(line, model)
        if p and max(math.dist(x, p[0]) for x in p) < 0.35:
            k = key_at(*p[0]).lower()
            if k in (("i", "a") if dec.lang == "en" else ("o",)):
                return [(k, 0.0)]
    return dec.predict(line, model, elapsed)


class Gesture:
    """Group one contact into a stroke. Ignore multi-touch until all lift."""

    def __init__(self):
        self.pressed_at = None
        self.reset()

    def drop(self):
        """Ignore the contact in progress until it lifts."""
        self.invalid |= self.start is not None

    def press(self, t):
        # A finger that pushes a key down types it. It isn't a stroke, however
        # long it stays, and the key can be reported just before the contact.
        self.pressed_at = t
        self.drop()

    def reset(self):
        self.start = None
        self.points = []
        self.invalid = False
        self.last = None

    def feed(self, t, pts):
        if not pts:
            if self.start is None:
                self.reset()
                return
            result = (
                None if self.invalid or t < self.last else (self.points, t - self.start)
            )
            self.reset()
            return result
        if self.start is None:
            self.start = t
            self.id = pts[0][0]
            if self.pressed_at is not None and t - self.pressed_at < 150:
                self.invalid = True
        if (
            len(pts) != 1
            or self.id != pts[0][0]
            or len(self.points) >= 800
            or (self.last is not None and t < self.last)
            or t - self.start > 5000
        ):
            self.invalid = True
        if not self.invalid:
            self.points.append(tuple(pts[0][1:3]))
        self.last = t


def language():
    return "tr" if saved("lang.json", "en") == "tr" else "en"


def choices(dec, line, model, elapsed, cap):
    m = matches(dec, line, model, elapsed)
    if not m or m[0][1] > 0.79:
        return [], False
    return [case(w, dec.lang, cap) for w, z in m[:3]], m[0][1] <= 0.45
