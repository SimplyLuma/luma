// SPDX-License-Identifier: Apache-2.0
// The panels of a foldable: which one is lit for a posture, at which scale.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {foldMonitors, foldPanels, readDisplayProfiles} from '../../src/luma-shell-presentation/safeAreas.js';

const profiles = name => readDisplayProfiles(readFileSync(
    new URL(`../../config/mobile/display-geometry/${name}.json`, import.meta.url), 'utf8'));
const panels = foldPanels(profiles('google-comet'));
assert.deepEqual(panels, {inner: 'DSI-2', outer: 'DSI-1'});
assert.equal(foldPanels(profiles('google-husky')), null, 'a phone with one panel');
assert.equal(foldPanels(null), null);

const spec = connector => [connector, '', '', ''];
const monitor = (connector, width, height, preferred, scales, current = false) =>
    [spec(connector), [[`${connector}@120`, width, height, 120, preferred, scales, {'is-current': current}]], {}];
const lit = (connector, x, scale, transform = 0, primary = true) => [x, 0, scale, transform, primary, [spec(connector)], {}];
const outer = current => monitor('DSI-1', 1080, 2342, 3, [1, 2, 2.75, 3], current);
const inner = (current, preferred = 2.75) => monitor('DSI-2', 2076, 2152, preferred, [1, 2, 2.75, 4], current);
const facing = (connector, scale, transform = 0) => [[0, 0, scale, transform, true, [[connector, `${connector}@120`, {}]]]];

const closed = [1, [outer(true), inner(false)], [lit('DSI-1', 0, 3)], {}];
assert.equal(foldMonitors(closed, panels, 'folded'), null, 'already so');
assert.deepEqual(foldMonitors(closed, panels, 'unfolded'), facing('DSI-2', 2.75));
assert.equal(foldMonitors(closed, panels, null), null, 'an unknown hinge changes nothing');
assert.equal(foldMonitors([1, [outer(true)], [lit('DSI-1', 0, 3)], {}], panels, 'unfolded'), null,
    'a panel that is not there leaves the other one lit');

// Both lit, as Mutter starts: only the facing one stays.
const both = [1, [outer(true), inner(true)], [lit('DSI-1', 0, 3), lit('DSI-2', 360, 2.75, 0, false)], {}];
assert.deepEqual(foldMonitors(both, panels, 'folded'), facing('DSI-1', 3));

// Held sideways, it stays sideways; a scale the person chose comes back.
const sideways = [1, [outer(true), inner(false, 2)], [lit('DSI-1', 0, 3, 1)], {}];
assert.deepEqual(foldMonitors(sideways, panels, 'unfolded'), facing('DSI-2', 2, 1));

// A panel that says nothing about its size: readable all the same.
assert.deepEqual(foldMonitors([1, [outer(true), inner(false, 1)], [lit('DSI-1', 0, 3)], {}], panels, 'unfolded'),
    facing('DSI-2', 2.75));

// A display on the cable stays, next to the panel in use.
const docked = [1, [outer(true), inner(false), monitor('DP-1', 1920, 1080, 1, [1, 2], true)],
    [lit('DSI-1', 0, 3), lit('DP-1', 360, 1, 0, false)], {}];
assert.deepEqual(foldMonitors(docked, panels, 'unfolded'),
    [...facing('DSI-2', 2.75), [755, 0, 1, 0, false, [['DP-1', 'DP-1@120', {}]]]]);
console.log('fold-screens: ok');
