// SPDX-License-Identifier: GPL-2.0-or-later
// The rules of a swap without a Shell: node model.mjs SOURCE (the extension).
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
const { HeldSuper, Visit, centredIn, neighbour, samePlace } =
  await import(pathToFileURL(`${process.argv[2]}/components/lumaSwap/swapModel.js`));
const rect = (x, y, width, height) => ({ x, y, width, height });

// Super counts while it is down, if it went down during the drag.
let key = new HeldSuper(false);
assert.equal(key.held, false);
key.press(); assert.equal(key.held, true);
key.sync(true); assert.equal(key.held, true);
key.release(); assert.equal(key.held, false);
for (let i = 0; i < 5; i++) { key.press(); key.release(); }
assert.equal(key.held, false);
key.press(); key.sync(false); assert.equal(key.held, false, "a release nobody saw");
key = new HeldSuper(true);
key.sync(true); assert.equal(key.held, false, "Super + drag only moves");
key.release(); key.press(); assert.equal(key.held, true, "pressed again it swaps");
key = new HeldSuper(false);
key.press(); key.press(); key.release(true); assert.equal(key.held, true, "the other Super is still down");
key.release(false); assert.equal(key.held, false);

// In the middle at the size it can take, never off the area.
const area = rect(0, 40, 1000, 700);
assert.deepEqual(centredIn({ width: 200, height: 100 }, rect(0, 40, 400, 300), area), rect(100, 140, 200, 100));
assert.deepEqual(centredIn({ width: 600, height: 500 }, rect(0, 40, 400, 300), area), rect(0, 40, 600, 500));
assert.deepEqual(centredIn({ width: 600, height: 500 }, rect(600, 440, 400, 300), area), rect(400, 240, 600, 500));
assert.deepEqual(centredIn({ width: 1200, height: 900 }, rect(600, 440, 400, 300), area), rect(0, 40, 1200, 900));

// A place is given back exactly, and a window that can't fill its place still
// holds all of it.
const tile = (monitor, x, r) => ({ monitor, kind: "tile", rect: r, tile: rect(x, 0, .5, 1) });
const left = tile(0, 0, rect(0, 40, 492, 700)), right = tile(0, .5, rect(508, 40, 492, 700));
assert.ok(samePlace(left, structuredClone(left)));
assert.ok(!samePlace(left, right));
assert.ok(!samePlace(left, { ...left, monitor: 1 }));
assert.ok(!samePlace(left, { ...left, rect: rect(0, 0, 492, 740) }), "the Dash took an edge meanwhile");
assert.ok(samePlace({ monitor: 1, kind: "max", rect: left.rect }, { monitor: 1, kind: "max", rect: right.rect }));
const mark = {}, home = { place: left, frame: rect(0, 40, 300, 300), originalSize: undefined };
const visit = new Visit(right, rect(604, 240, 300, 300), mark, home);
assert.ok(visit.holds(rect(604, 240, 300, 300), mark, false));
assert.ok(visit.holds(rect(604, 240, 292, 285), mark, false), "a terminal takes whole rows");
assert.ok(!visit.holds(rect(604, 240, 300, 300), {}, false), "tiled anew since");
assert.ok(!visit.holds(rect(100, 240, 300, 300), mark, false), "moved since");
assert.ok(!visit.holds(rect(604, 240, 300, 300), mark, true), "maximized since");
assert.equal(visit.back(structuredClone(left)), home);
assert.equal(visit.back(right), null);

// The window beside, not any window further on in that direction.
const at = rect(0, 0, 300, 400);
const others = [rect(316, 0, 700, 816), rect(0, 416, 300, 400), rect(1032, 0, 300, 400)];
assert.equal(neighbour(at, others, "right"), 0);
assert.equal(neighbour(at, others, "down"), 1);
assert.equal(neighbour(at, others, "left"), -1);
assert.equal(neighbour(at, others, "up"), -1);
assert.equal(neighbour(others[0], [at, others[1], others[2]], "left"), 0);
assert.equal(neighbour(others[2], [at, others[0]], "left"), 1);
assert.equal(neighbour(at, [others[0], structuredClone(others[0])], "right"), 0, "of two in a zone the front one");
console.log("swap model: all good");
