// SPDX-License-Identifier: GPL-2.0-or-later
// Glide's pointer (Shell patches 0413, 0422): the device that does not have
// the pointer hides it. The controlling device while its pointer is away;
// the controlled device once the pointer has left it again, until it comes
// back or this device's own pointer moves, also after the session ends.
// While another device has Hopped in (0424), Glide offers no device.
// Every monitor side no other monitor shares is an edge (0427).
// Run: gjs -m glide-pointer-policy.js js/ui/lumaGlidePointer.js js/ui/lumaGlide.js
// (node glide-pointer-policy.js ... works too).
const gjs = typeof globalThis.ARGV !== 'undefined';
const args = gjs ? globalThis.ARGV : process.argv.slice(2);
const GLib = gjs ? (await import('gi://GLib')).default : null;
const fs = gjs ? null : await import('node:fs');
const url = gjs ? null : await import('node:url');
const read = path => (gjs ? new TextDecoder().decode(GLib.file_get_contents(path)[1])
    : fs.readFileSync(path, 'utf8'));
const uri = path => (gjs
    ? GLib.filename_to_uri(GLib.canonicalize_filename(path, GLib.get_current_dir()), null)
    : url.pathToFileURL(path).href);
const print = gjs ? globalThis.print : console.log;

let passed = 0;
function check(value, message) {
    if (!value)
        throw new Error(`FAIL: ${message}`);
    passed++;
}

const M = await import(uri(args[0]));
const glide = read(args[1]);
const up = {daemon: true, open: true};
const hidden = (p, state) => p.hidden({...up, state});

// The controlling device: hidden while away, shown when home.
let p = new M.PointerPolicy();
check(!hidden(p, 'idle') && !hidden(p, 'armed'), 'idle and armed show the pointer');
check(hidden(p, 'away'), 'away hides it');
p.crossed('out', 'armed', 0, 430, 0);
check(!p.left, 'an "out" on the controlling device is not the controlled side leaving');
p.crossed('home', 'armed', 2, 430, 10);
check(!hidden(p, 'armed'), 'home shows it');
check(!p.hidden({daemon: true, open: false, state: 'away'}), 'locked: shown');
check(!p.hidden({daemon: false, open: true, state: 'away'}), 'no daemon: shown');

// The controlled device: shown while the pointer is here, hidden once it
// leaves (the reported bug: it stayed drawn where it left).
p = new M.PointerPolicy();
p.crossed('in', 'controlled', 1, 500, 0);
check(!hidden(p, 'controlled'), 'the pointer is here: shown');
p.crossed('out', 'controlled', 1, 512, 1000);
check(p.left && hidden(p, 'controlled'), 'it left (crossing back): hidden');
check(hidden(p, 'idle'), 'still hidden after Stop ends the session');
// Glide's own last move landing just after "out" does not count.
check(!p.moved(0, 512, 1000 + M.SETTLE_MS - 1) && hidden(p, 'controlled'), 'a late injected move keeps it hidden');
// Nothing moved: a repeated position is not motion.
check(!p.moved(0, 512, 1000 + M.SETTLE_MS + 500) && hidden(p, 'controlled'), 'no motion keeps it hidden');
check(p.moved(40, 520, 1000 + M.SETTLE_MS + 600) && !hidden(p, 'idle'), "this device's own pointer shows it");
check(!p.left, 'nothing left to wait for');

// Coming back shows it; Esc, the fail-safe and Stop send "out" the same way.
p.crossed('out', 'controlled', 1, 512, 0);
p.crossed('in', 'controlled', 1, 300, 50);
check(!hidden(p, 'controlled'), 'crossing in again shows it');
p.crossed('out', 'controlled', 1, 512, 0);
check(!p.hidden({daemon: true, open: false, state: 'controlled'}), 'a lock shows it');
p.reset();
check(!hidden(p, 'idle'), 'reset (lock, daemon gone) shows it');

// lumaGlide.js asks the policy and watches the pointer only while waiting.
check(/import \{PointerPolicy, offeredPeers, outerEdges\} from '\.\/lumaGlidePointer\.js';/.test(glide),
    'lumaGlide.js imports the policy');
check(/_pointerPolicy\.crossed\(kind, this\._session\.state/.test(glide), 'Crossed feeds the policy');
check(/_pointerPolicy\.hidden\(/.test(glide), '_syncPointer asks the policy');
check(/connect\('position-invalidated'/.test(glide) && /_pointerPolicy\.moved\(/.test(glide),
    'local motion ends the hide');
check((glide.match(/_pointerPolicy\.reset\(\)/g) ?? []).length >= 2, 'lock and the daemon vanishing reset it');
const onCrossed = glide.slice(glide.indexOf('    _onCrossed('));
check(onCrossed.indexOf('_pointerPolicy.crossed') < onCrossed.indexOf('reduceFeedback()'),
    'the policy hears every crossing, also with reduced feedback');

// Hop in progress (0424): the device viewing this one over Hop popped
// Glide's edge picker here and was offered in it.
const xps = {device: '11111111-2222-4333-8444-555555555555', name: 'robins-xps', cls: 'computer'};
const tv = {device: 'b1', name: 'Living room', cls: 'tv'};
const viewing = [{id: 'f8b4e7bccfe4', direction: 'incoming', device: xps.device, name: xps.name, state: 'active'}];
const offer = o => M.offeredPeers([xps, tv], {open: true, useOthers: true, hosting: [], ...o});
check(offer({}).length === 2, 'no Hop session: every peer is offered');
check(offer({hosting: viewing}).length === 0, 'while Hopped into: nothing is offered');
check(!offer({hosting: viewing}).some(p => p.device === xps.device), 'never the device viewing this one');
check(offer({open: false}).length === 0 && offer({useOthers: false}).length === 0, 'locked or switched off: nothing');
check(offer({hosting: undefined}).length === 2, 'no luma-hop: every peer is offered');

const hop = read(args[1].replace(/lumaGlide\.js$/, 'lumaHop.js'));
const body = name => glide.slice(glide.indexOf(`    ${name}`), glide.indexOf('\n    }\n', glide.indexOf(`    ${name}`)));
check(/offeredPeers\(this\._peers, \{[^}]*hosting: Main\.lumaHop\?\.hosting/.test(body('get peers()')),
    'Glide offers what the rule allows, given Hop\'s sessions');
check(/if \(!this\.peers\.length\)\s+return;/.test(body('_syncBarriers()')), 'no offered peer: no barriers');
check(/const peers = this\.peers;/.test(body('_pop(edge, along)')) && /new Picker\(this, edge, along, peers,/.test(body('_pop(edge, along)')),
    'the picker lists only offered peers');
check(/this\.peers\.find\(/.test(body('async glideTo(')), 'glideTo goes only to an offered peer');
const changed = body('hostingChanged()');
check(/_picker\?\.close\(\)/.test(changed) && /_syncBarriers\(\)/.test(changed),
    'a Hop session starting closes the picker and drops the barriers');
const setHosting = hop.slice(hop.indexOf('    _setHosting('), hop.indexOf('    stopHosting('));
check(/this\.hosting = list;/.test(setHosting) &&
    setHosting.indexOf('this.hosting = list;') < setHosting.indexOf('Main.lumaGlide?.hostingChanged?.()'),
    'Hop tells Glide after its sessions change');
check(/s\.direction === 'incoming' && s\.state === 'active'/.test(hop), 'hosting is the active incoming sessions');

// The edges (0427). Three monitors: left external, middle external (primary),
// right the laptop panel, at different scales, so their heights differ and
// they sit centred on each other. Only the edges on the layout's bounding box
// were offered: the left one's top, left and bottom, the panel's right, and
// nothing on the middle one.
const at = (x, y, w, h, scale) => ({x, y, width: Math.round(w / scale), height: Math.round(h / scale)});
const names = (monitors, edges) => edges.map(e => `${monitors.indexOf(e.monitor)}:${e.side}`).sort().join(' ');
const everyOuter = '0:bottom 0:left 0:top 1:bottom 1:top 2:bottom 2:right 2:top';
const layouts = {
    '1.0 / 2.0 / 1.5': [at(0, 0, 2560, 1440, 1), at(2560, 180, 3840, 2160, 2), at(4480, 120, 2880, 1800, 1.5)],
    '1.0 / 1.0 / 2.0': [at(0, 0, 2560, 1440, 1), at(2560, 180, 1920, 1080, 1), at(4480, 270, 2880, 1800, 2)],
    '1.0 / 1.25 / 2.0': [at(0, 360, 1920, 1080, 1), at(1920, 0, 3200, 1800, 1.25), at(4480, 660, 2880, 1800, 2)],
};
for (const [scales, monitors] of Object.entries(layouts))
    check(names(monitors, M.outerEdges(monitors)) === everyOuter,
        `${scales}: the top and bottom of all three, the left one's left, the panel's right ` +
        `(got ${names(monitors, M.outerEdges(monitors))})`);
const one = [{x: 0, y: 0, width: 1920, height: 1200}];
check(names(one, M.outerEdges(one)) === '0:bottom 0:left 0:right 0:top', 'one monitor: all four sides');
const stacked = [{x: 0, y: 0, width: 2560, height: 1440}, {x: 1280, y: 1440, width: 1920, height: 1200}];
check(names(stacked, M.outerEdges(stacked)) === '0:left 0:right 0:top 1:bottom 1:left 1:right',
    'stacked half over: the shared bottom and top are not edges');
const corner = [{x: 0, y: 0, width: 100, height: 100}, {x: 100, y: 100, width: 100, height: 100}];
check(M.outerEdges(corner).length === 8, 'monitors meeting at a corner share no edge');
const [, middle] = layouts['1.0 / 2.0 / 1.5'];
const middleTop = M.outerEdges(layouts['1.0 / 2.0 / 1.5']).find(e => e.monitor === middle && e.side === 'top');
check(middleTop.line === 180 && middleTop.from === 2560 && middleTop.to === 4480, 'the middle top is its own line and stretch');
check(!/layoutBox/.test(glide), 'no edge is placed on the bounding box');
check(/x2: vertical \? edge\.line : edge\.to - 1/.test(glide) && /y2: vertical \? edge\.to - 1 : edge\.line/.test(glide),
    'barrier ends stop short of a neighbour');
check(/\{left: edge\.line, right: edge\.line - 1\}\[edge\.side\] \?\? clamp\(along, edge\.from, edge\.to - 1\)/.test(body('enter(edge, along)')),
    'a pick warps onto its own edge, not the bounding box');

print(`glide-pointer-policy: ${passed} checks passed`);
