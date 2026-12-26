# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Murat Angin
"""Decoder and layout regression tests, with independent simulated orientations."""

import tempfile
from pathlib import Path

import glide as g
from bench import stroke

tmp = tempfile.TemporaryDirectory()
g.CONFIG = Path(tmp.name) / "settings"
for transform in [
    lambda x, y: (54 + 108 * x, 75 + 150 * y),
    lambda x, y: (1040 - 106 * x, 525 - 150 * y),
    lambda x, y: (995 - 97 * x + 8 * y, 52 + 4 * x + 136 * y),
    lambda x, y: (85 + 128 * y, 32 + 59 * x),
]:
    centers = [transform(*g.KEYS[k]) for k in g.TARGETS]
    m = g.fit(centers)
    for k in "qwertyuiopasdfghjklzxcvbnm":
        x, y = g.KEYS[k]
        for dx, dy in ((0, 0), (-0.34, 0.28), (0.35, -0.32)):
            assert g.key_at(*g.project(m, *transform(x + dx, y + dy))) == k.upper()
    g.save("centers.json", centers)
    assert g.load_model() == m
    assert (g.CONFIG / "centers.json").stat().st_mode & 0o777 == 0o600
assert (
    g.key_at(4.5, 3) == g.tr("Space")
    and g.key_at(8, 3) == "Fn"
    and g.key_at(-1, 4) == ""
)
for bad in [
    [],
    [(14, 22)] * 9,
    centers[:-1] + [(1000, 100)],
    [(1150, 0)] + centers[1:],
]:
    try:
        g.fit(bad)
    except ValueError:
        continue
    raise AssertionError(bad)
print(
    "4 orientations x 26 keys x 3 locations, Fn + space, saved model, invalid calibration OK"
)
gst = g.Gesture()
assert gst.feed(1, [[1, 0, 0, 73]]) is None
assert gst.feed(200, [[1, 10, 0, 70], [2, 20, 20, 77]]) is None
assert gst.feed(220, []) is None
assert gst.feed(310, [[1, 110, 90, 73]]) is None
assert gst.feed(350, [[2, 110, 90, 71]]) is None
assert gst.feed(390, []) is None
assert gst.feed(370, [[1, 110, 90, 73]]) is None
assert gst.feed(377, [[1, 160, 90, 73]]) is None
assert gst.feed(375, [[1, 270, 90, 73]]) is None
assert gst.feed(395, []) is None
for j in range(805):
    gst.feed(401 + j, [[1, 110, 90, 73]])
assert gst.feed(1300, []) is None
for j in range(6):
    gst.feed(1600 + 10 * j, [[1, j * 55, 100, 75]])
assert gst.feed(1670, []) == ([(j * 55, 100) for j in range(6)], 70)
print("multi-contact, ID switch, overflow, normal stroke OK")


def hold(*before, during=()):
    """A finger resting on A for 450 ms, as when that key is pressed slowly."""
    gst = g.Gesture()
    for t in before:
        gst.press(t)
    for t in range(1000, 1450, 10):
        if t in during:
            gst.press(t)
        assert gst.feed(t, [[1, 54, 225, 73]]) is None
    return gst.feed(1450, []), gst


typed = g.Decoder("en")
line, ms = hold()[0]
assert g.choices(typed, line, g.DEFAULT, ms, False) == (["a"], True)
assert hold(990)[0] is None and hold(during=(1030,))[0] is None
assert hold(500)[0] is not None  # an earlier key says nothing about this one
result, gst = hold(during=(1030,))
for j in range(6):
    gst.feed(1600 + 10 * j, [[1, j * 55, 100, 75]])
assert gst.feed(1670, []) is not None
gst.feed(1700, [[1, 54, 225, 73]])
gst.drop()  # the text changed under a resting finger
gst.feed(1720, [[1, 54, 225, 73]])
assert gst.feed(2100, []) is None
print("pressed keys never become a word, the next stroke does OK")
for lang, words in [
    (
        "en",
        "hello world keyboard programming linux swipe terminal test good thank you quick brown fox",
    ),
    ("tr", "merhaba dünya teşekkür günaydın nasılsın türkçe yazılım klavye"),
]:
    d = g.Decoder(lang)
    for w in words.split():
        trace = stroke(w, 0)
        words, auto = g.choices(d, trace, g.DEFAULT, 400, False)
        assert w == words[0] and auto, (w, words)
    assert not d.predict([(100, 100)] * 20, g.DEFAULT, 210)
    assert not d.predict([(100, 100), (500, 100), (600, 130)], g.DEFAULT, 18)
    assert not d.predict([(100, 540), (500, 510), (600, 528)], g.DEFAULT, 300)
    assert not d.predict([(100, 50), (450, 65), (600, 90)], g.DEFAULT, 7000)
    if lang == "en":
        for k in "ai":
            x, y = g.KEYS[k]
            assert g.choices(
                d, [((x + 0.5) * 108, (y + 0.5) * 150)], g.DEFAULT, 450, False
            )[0][0] == ("I" if k == "i" else k)
    assert not g.valid_word("bad word", lang)
    assert g.valid_word("titanplus", lang)
    g.save("words-" + lang + ".json", ["titanplus"])
    custom = g.Decoder(lang)
    assert custom.predict(stroke("titanplus", 0), g.DEFAULT, 640)[0][0] == "titanplus"
    g.save("words-" + lang + ".json", [])
    assert "titanplus" not in g.Decoder(lang).words
    print(lang, "core words, tap suppression, privacy, custom word insert/remove OK")
assert (
    g.case("istanbul", "tr", True) == "İstanbul"
    and g.case("ışık", "tr", True) == "Işık"
)
