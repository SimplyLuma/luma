// SPDX-License-Identifier: GPL-2.0-or-later
// Glide's pointer (Shell patches 0413, 0422): the device that does not have
// the pointer hides it. The controlling device while its pointer is away;
// the controlled device once the pointer has left it again, until it comes
// back or this device's own pointer moves, also after the session ends.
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
check(/import \{PointerPolicy\} from '\.\/lumaGlidePointer\.js';/.test(glide), 'lumaGlide.js imports the policy');
check(/_pointerPolicy\.crossed\(kind, this\._session\.state/.test(glide), 'Crossed feeds the policy');
check(/_pointerPolicy\.hidden\(/.test(glide), '_syncPointer asks the policy');
check(/connect\('position-invalidated'/.test(glide) && /_pointerPolicy\.moved\(/.test(glide),
    'local motion ends the hide');
check((glide.match(/_pointerPolicy\.reset\(\)/g) ?? []).length >= 2, 'lock and the daemon vanishing reset it');
const onCrossed = glide.slice(glide.indexOf('    _onCrossed('));
check(onCrossed.indexOf('_pointerPolicy.crossed') < onCrossed.indexOf('reduceFeedback()'),
    'the policy hears every crossing, also with reduced feedback');

print(`glide-pointer-policy: ${passed} checks passed`);
