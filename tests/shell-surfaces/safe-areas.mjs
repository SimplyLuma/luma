import assert from 'node:assert/strict';
import {readdirSync, readFileSync} from 'node:fs';
import {exclusionUnder, readDisplayProfiles} from '../../src/luma-shell-presentation/safeAreas.js';

// The resting notification nub, with its touch target, on a 1080 x 2342 panel at 300 %.
const monitor = {x: 0, y: 0, width: 1080, height: 2342};
const nub = {x: 474, y: 0, width: 132, height: 132};
const profile = cutouts => ({nativeWidth: 1080, nativeHeight: 2342, cutouts});
const under = cutouts => exclusionUnder(profile(cutouts), monitor, nub);
assert.equal(under([{x: 484, y: 0, width: 112, height: 152}]), true, 'an entry that starts at the edge');
assert.equal(under([{x: 500, y: 28, width: 80, height: 80}]), true, 'an entry of the hole alone');
assert.equal(under([{x: 0, y: 0, width: 48, height: 48}, {x: 1032, y: 0, width: 48, height: 48}]), false, 'round corners');
assert.equal(under([{x: 40, y: 20, width: 90, height: 90}]), false, 'a hole at the side');
assert.equal(under([{x: 500, y: 2200, width: 80, height: 80}]), false, 'something at the bottom');
assert.equal(exclusionUnder(null, monitor, nub), false, 'no profile');
// Turned by a quarter the hole is at the side, not under the nub.
assert.equal(exclusionUnder({...profile([{x: 484, y: 0, width: 112, height: 152}]), transform: 1},
    {x: 0, y: 0, width: 2342, height: 1080}, {x: 1105, y: 0, width: 132, height: 132}), false);
const folder = new URL('../../config/mobile/display-geometry/', import.meta.url);
let names = [];
try { names = readdirSync(folder).filter(name => name.endsWith('.json')); } catch { /* a sparse checkout */ }
for (const name of names)
    assert.ok(readDisplayProfiles(readFileSync(new URL(name, folder), 'utf8')), name);
console.log('Safe areas: the nub and the camera hole passed');
